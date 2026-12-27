use std::collections::HashMap;
use std::sync::Arc;
use std::time::Instant;
use tokio::sync::RwLock;

use axum::{
    extract::{Query, State},
    http::{Extensions, StatusCode},
    Json,
};
use serde::{Deserialize, Serialize};

use crate::auth::jwt;
use crate::AppState;

const MAX_PROMPT_LEN: usize = 2000;
const MAX_LYRICS_LEN: usize = 10_000;
const MAX_STYLE_LEN: usize = 500;
const MAX_TITLE_LEN: usize = 200;
const CACHE_TTL_SECS: u64 = 4 * 60 * 60; // 4 hours

// ── In-memory task cache (populated by callback) ──

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct SunoTaskData {
    pub status: String,
    pub suno_data: Option<Vec<SunoSongData>>,
    #[serde(skip)]
    pub created_at: Option<Instant>,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct SunoSongData {
    #[serde(default, deserialize_with = "deserialize_optional_string")]
    pub id: Option<String>,
    // Accept both snake_case (callback) and camelCase (polling)
    #[serde(alias = "audioUrl", alias = "audio_url")]
    pub audio_url: Option<String>,
    #[serde(alias = "streamAudioUrl", alias = "stream_audio_url")]
    pub stream_audio_url: Option<String>,
    #[serde(alias = "imageUrl", alias = "image_url")]
    pub image_url: Option<String>,
    #[serde(alias = "sourceImageUrl", alias = "source_image_url")]
    pub source_image_url: Option<String>,
    #[serde(alias = "sourceAudioUrl", alias = "source_audio_url")]
    pub source_audio_url: Option<String>,
    pub title: Option<String>,
    pub tags: Option<String>,
    #[serde(default, deserialize_with = "deserialize_optional_f64")]
    pub duration: Option<f64>,
    pub prompt: Option<String>,
    #[serde(default, alias = "createTime", alias = "create_time", deserialize_with = "deserialize_optional_string")]
    pub create_time: Option<String>,
}

fn deserialize_optional_f64<'de, D>(deserializer: D) -> Result<Option<f64>, D::Error>
where
    D: serde::Deserializer<'de>,
{
    let val = serde_json::Value::deserialize(deserializer)?;
    match val {
        serde_json::Value::Null => Ok(None),
        serde_json::Value::Number(n) => Ok(n.as_f64()),
        serde_json::Value::String(s) => Ok(s.parse::<f64>().ok()),
        _ => Ok(None),
    }
}

fn deserialize_optional_string<'de, D>(deserializer: D) -> Result<Option<String>, D::Error>
where
    D: serde::Deserializer<'de>,
{
    let val = serde_json::Value::deserialize(deserializer)?;
    match val {
        serde_json::Value::Null => Ok(None),
        serde_json::Value::String(s) => Ok(Some(s)),
        serde_json::Value::Number(n) => Ok(Some(n.to_string())),
        other => Ok(Some(other.to_string())),
    }
}

pub type SunoTaskCache = Arc<RwLock<HashMap<String, SunoTaskData>>>;

pub fn new_task_cache() -> SunoTaskCache {
    Arc::new(RwLock::new(HashMap::new()))
}

// ── Request/Response types ──

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct GenerateRequest {
    pub prompt: Option<String>,
    pub style: Option<String>,
    pub title: Option<String>,
    pub lyrics: Option<String>,
    pub model: Option<String>,
    pub instrumental: Option<bool>,
    pub custom_mode: Option<bool>,
}

#[derive(Serialize)]
pub struct GenerateResponse {
    pub task_id: String,
}

#[derive(Deserialize)]
pub struct StatusQuery {
    #[serde(rename = "taskId")]
    pub task_id: String,
}

#[derive(Serialize)]
pub struct StatusResponse {
    pub status: String,
    pub songs: Vec<SongVariant>,
}

#[derive(Serialize)]
pub struct SongVariant {
    pub id: String,
    pub audio_url: Option<String>,
    pub stream_audio_url: Option<String>,
    pub image_url: Option<String>,
    pub title: String,
    pub tags: String,
    pub duration: Option<f64>,
    pub lyrics: String,
}

#[derive(Deserialize)]
pub struct DownloadQuery {
    #[serde(rename = "taskId")]
    pub task_id: String,
    #[serde(rename = "songIndex")]
    pub song_index: usize,
    /// "audio" or "image"
    #[serde(default = "default_download_type")]
    pub r#type: String,
}

fn default_download_type() -> String {
    "audio".to_string()
}

#[derive(Serialize)]
pub struct CreditsResponse {
    pub credits: i64,
}

// ── Lyrics types ──

#[derive(Deserialize)]
pub struct GenerateLyricsRequest {
    pub prompt: String,
}

#[derive(Serialize)]
pub struct GenerateLyricsResponse {
    pub task_id: String,
}

#[derive(Deserialize)]
pub struct LyricsStatusQuery {
    #[serde(rename = "taskId")]
    pub task_id: String,
}

#[derive(Serialize)]
pub struct LyricsStatusResponse {
    pub status: String,
    pub title: Option<String>,
    pub text: Option<String>,
}

// ── Callback payload ──

#[derive(Deserialize, Debug)]
#[serde(rename_all = "camelCase")]
pub struct SunoCallbackPayload {
    pub task_id: Option<String>,
    pub status: Option<String>,
    pub suno_data: Option<Vec<SunoSongData>>,
    // lyrics callback fields
    pub data: Option<SunoLyricsCallbackData>,
}

#[derive(Deserialize, Debug, Clone)]
pub struct SunoLyricsCallbackData {
    pub title: Option<String>,
    pub text: Option<String>,
    pub status: Option<String>,
}

// ── Helpers ──

fn require_api_key(config: &crate::config::Config) -> Result<&str, (StatusCode, String)> {
    let key = &config.suno_api_key;
    if key.is_empty() {
        return Err((
            StatusCode::INTERNAL_SERVER_ERROR,
            "Suno API key not configured".to_string(),
        ));
    }
    Ok(key.as_str())
}

const CREDITS_PER_SONG: i32 = 12;
const CREDITS_PER_LYRICS: i32 = 1;
pub const DAILY_PREMIUM_ALLOWANCE: i32 = 40;

#[derive(Debug, Clone)]
struct DeductionResult {
    from_daily: i32,
    from_purchased: i32,
}

/// Atomically deduct credits. Admins: free. Premium: daily first, then purchased. Others: purchased only.
async fn deduct_credits(
    db: &sqlx::PgPool,
    user_id: i32,
    cost: i32,
) -> Result<Option<DeductionResult>, (StatusCode, String)> {
    // Single atomic query: compute daily vs purchased split, deduct, return result.
    // FOR UPDATE locks the row to prevent concurrent races.
    let row: Option<(i32, i32, i32)> = sqlx::query_as(
        r#"
        WITH state AS (
            SELECT id, credit_balance, is_admin,
                premium_until IS NOT NULL AND premium_until > NOW() as is_premium,
                CASE WHEN daily_credits_date = CURRENT_DATE THEN daily_credits_used ELSE 0 END as used_today
            FROM users WHERE id = $1 FOR UPDATE
        ),
        calc AS (
            SELECT
                CASE WHEN is_admin THEN 0
                     WHEN is_premium THEN LEAST($2, GREATEST(0, $3 - used_today))
                     ELSE 0 END as from_daily,
                CASE WHEN is_admin THEN 0
                     WHEN is_premium THEN GREATEST(0, $2 - LEAST($2, GREATEST(0, $3 - used_today)))
                     ELSE $2 END as from_purchased,
                is_admin
            FROM state
        )
        UPDATE users SET
            daily_credits_date = CURRENT_DATE,
            daily_credits_used = CASE WHEN daily_credits_date = CURRENT_DATE THEN daily_credits_used ELSE 0 END
                + (SELECT from_daily FROM calc),
            credit_balance = credit_balance - (SELECT from_purchased FROM calc)
        FROM calc
        WHERE users.id = $1
            AND (calc.is_admin OR credit_balance >= calc.from_purchased)
        RETURNING
            credit_balance,
            (SELECT from_daily FROM calc),
            (SELECT from_purchased FROM calc)
        "#,
    )
    .bind(user_id)
    .bind(cost)
    .bind(DAILY_PREMIUM_ALLOWANCE)
    .fetch_optional(db)
    .await
    .map_err(|e| (StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;

    match row {
        Some((_, from_daily, from_purchased)) => {
            if from_daily == 0 && from_purchased == 0 {
                // Admin — no deduction
                Ok(None)
            } else {
                Ok(Some(DeductionResult { from_daily, from_purchased }))
            }
        }
        None => Err((
            StatusCode::PAYMENT_REQUIRED,
            format!("Insufficient credits ({} required). Top up at /balance", cost),
        )),
    }
}

/// Try legacy credits first. If insufficient, deduct from OutLayer balance via payment check.
/// Returns (Option<DeductionResult>, bool) — bool = true if paid from OutLayer balance.
async fn deduct_credits_or_balance(
    state: &crate::AppState,
    user_id: i32,
    cost_credits: i32,
) -> Result<(Option<DeductionResult>, bool), (StatusCode, String)> {
    // 1. Try legacy credits (daily + purchased)
    match deduct_credits(&state.db, user_id, cost_credits).await {
        Ok(result) => return Ok((result, false)),
        Err((StatusCode::PAYMENT_REQUIRED, _)) => {
            // Fall through to OutLayer balance
        }
        Err(e) => return Err(e),
    }

    // 2. Try OutLayer balance: 1 credit = $0.01, so cost_credits credits = cost_credits cents
    let cost_cents = cost_credits as u64;
    let raw_amount = cost_cents * 10_000; // cents → raw USDC (6 decimals)

    let api_key: Option<String> = sqlx::query_scalar(
        "SELECT outlayer_api_key FROM users WHERE id = $1"
    )
    .bind(user_id)
    .fetch_one(&state.db)
    .await
    .map_err(|e| (StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;

    let Some(api_key) = api_key else {
        return Err((StatusCode::PAYMENT_REQUIRED,
            format!("Insufficient credits ({} required). Top up at /balance", cost_credits)));
    };

    if state.config.treasury_agent_key.is_empty() {
        return Err((StatusCode::SERVICE_UNAVAILABLE, "Balance payments are not configured".to_string()));
    }

    // Pay treasury via check. Generation starts only once the claim settled;
    // a failed claim reclaims the check back to the user.
    super::outlayer::pay_via_check(
        &state.http_client,
        &api_key,
        super::wallet::default_token(),
        &raw_amount.to_string(),
        "AI song generation",
        "suno-generation",
        &[super::outlayer::Leg {
            api_key: state.config.treasury_agent_key.clone(),
            amount: None,
            label: "treasury".to_string(),
        }],
        false,
    )
    .await
    .map_err(|(_, e)| {
        let lower = e.to_lowercase();
        if lower.contains("insufficient") || lower.contains("balance") {
            (StatusCode::PAYMENT_REQUIRED,
                format!("Insufficient balance (${:.2} required). Top up at /balance", cost_cents as f64 / 100.0))
        } else {
            (StatusCode::BAD_GATEWAY, format!("Payment failed: {}", e))
        }
    })?;

    tracing::info!(user_id, cost_cents, "Deducted from OutLayer balance for AI generation");

    Ok((None, true))
}

/// Refund OutLayer balance deduction by adding credits to user's account.
/// Money already went to treasury — we compensate with platform credits instead.
async fn refund_balance_deduction(
    db: &sqlx::PgPool,
    user_id: i32,
    cost_credits: i32,
    reason: &str,
) {
    match sqlx::query(
        "UPDATE users SET credit_balance = credit_balance + $1 WHERE id = $2"
    )
    .bind(cost_credits)
    .bind(user_id)
    .execute(db)
    .await {
        Ok(_) => tracing::info!(user_id, cost_credits, %reason, "Refunded as credits after balance deduction"),
        Err(e) => tracing::error!(user_id, %reason, "Credit refund failed: {}", e),
    }
}

/// Refund credits after a failed API call. Reverses daily and purchased amounts.
async fn refund_credits(
    db: &sqlx::PgPool,
    user_id: i32,
    deduction: &DeductionResult,
    action: &str,
    reference_id: &str,
) {
    let total = deduction.from_daily + deduction.from_purchased;

    let refund_result = sqlx::query(
        r#"
        UPDATE users SET
            credit_balance = credit_balance + $2,
            daily_credits_used = GREATEST(0,
                CASE WHEN daily_credits_date = CURRENT_DATE THEN daily_credits_used ELSE 0 END - $3)
        WHERE id = $1
        "#,
    )
    .bind(user_id)
    .bind(deduction.from_purchased)
    .bind(deduction.from_daily)
    .execute(db)
    .await;

    if let Err(e) = refund_result {
        tracing::error!(user_id, error = %e, "Failed to refund credits");
    }

    // Audit trail for refund (negative credits_spent)
    sqlx::query(
        "INSERT INTO credit_usage (user_id, credits_spent, from_daily, from_purchased, action, reference_id) \
         VALUES ($1, $2, $3, $4, $5, $6)",
    )
    .bind(user_id)
    .bind(-total)
    .bind(-deduction.from_daily)
    .bind(-deduction.from_purchased)
    .bind(action)
    .bind(reference_id)
    .execute(db)
    .await
    .ok();

    tracing::warn!(user_id, from_daily = deduction.from_daily, from_purchased = deduction.from_purchased,
        "Refunded {} credits after failure", total);
}

/// Insert credit usage audit row.
async fn log_credit_usage(
    db: &sqlx::PgPool,
    user_id: i32,
    deduction: &DeductionResult,
    action: &str,
    reference_id: &str,
) {
    let total = deduction.from_daily + deduction.from_purchased;
    let result = sqlx::query(
        "INSERT INTO credit_usage (user_id, credits_spent, from_daily, from_purchased, action, reference_id) \
         VALUES ($1, $2, $3, $4, $5, $6)",
    )
    .bind(user_id)
    .bind(total)
    .bind(deduction.from_daily)
    .bind(deduction.from_purchased)
    .bind(action)
    .bind(reference_id)
    .execute(db)
    .await;
    if let Err(e) = result {
        tracing::error!(user_id, error = %e, "Failed to log credit usage");
    }
}

fn prune_cache(cache: &mut HashMap<String, SunoTaskData>, max: usize) {
    if cache.len() <= max {
        return;
    }
    let now = Instant::now();
    let stale_keys: Vec<String> = cache
        .iter()
        .filter(|(_, v)| {
            v.created_at
                .map(|t| now.duration_since(t).as_secs() > CACHE_TTL_SECS)
                .unwrap_or(true)
        })
        .map(|(k, _)| k.clone())
        .collect();
    for key in stale_keys {
        cache.remove(&key);
    }
    // If still over max, remove oldest
    while cache.len() > max {
        if let Some(key) = cache.keys().next().cloned() {
            cache.remove(&key);
        } else {
            break;
        }
    }
}

/// Build SunoSongData from a raw JSON object. The Suno API may send both
/// camelCase and snake_case spellings of the same field in one object, which
/// serde's derive rejects as a duplicate field — so extract fields manually.
fn song_from_value(v: &serde_json::Value) -> SunoSongData {
    fn pick_str(v: &serde_json::Value, keys: &[&str]) -> Option<String> {
        keys.iter().find_map(|k| match &v[*k] {
            serde_json::Value::String(s) => Some(s.clone()),
            serde_json::Value::Number(n) => Some(n.to_string()),
            _ => None,
        })
    }
    fn pick_f64(v: &serde_json::Value, keys: &[&str]) -> Option<f64> {
        keys.iter().find_map(|k| match &v[*k] {
            serde_json::Value::Number(n) => n.as_f64(),
            serde_json::Value::String(s) => s.parse().ok(),
            _ => None,
        })
    }
    SunoSongData {
        id: pick_str(v, &["id"]),
        audio_url: pick_str(v, &["audioUrl", "audio_url"]),
        stream_audio_url: pick_str(v, &["streamAudioUrl", "stream_audio_url"]),
        image_url: pick_str(v, &["imageUrl", "image_url"]),
        source_image_url: pick_str(v, &["sourceImageUrl", "source_image_url"]),
        source_audio_url: pick_str(v, &["sourceAudioUrl", "source_audio_url"]),
        title: pick_str(v, &["title"]),
        tags: pick_str(v, &["tags"]),
        duration: pick_f64(v, &["duration"]),
        prompt: pick_str(v, &["prompt"]),
        create_time: pick_str(v, &["createTime", "create_time"]),
    }
}

fn parse_suno_songs(data: Option<&[SunoSongData]>) -> Vec<SongVariant> {
    data.map(|songs| {
        songs
            .iter()
            .map(|s| SongVariant {
                id: s.id.clone().unwrap_or_default(),
                audio_url: s.audio_url.clone(),
                stream_audio_url: s.stream_audio_url.clone(),
                image_url: s.image_url.clone(),
                title: s.title.clone().unwrap_or_default(),
                tags: s.tags.clone().unwrap_or_default(),
                duration: s.duration,
                lyrics: s.prompt.clone().unwrap_or_default(),
            })
            .collect()
    })
    .unwrap_or_default()
}

// ── Handlers ──

/// POST /api/suno/generate — proxy music generation to Suno API
/// Models sunoapi.org accepts (docs.sunoapi.org/suno-api/generate-music); all cost the same.
const SUNO_MODELS: &[&str] = &[
    "V6_1", "V6_1_WILD", "V6", "V6_WILD", "V6_MINI", "V5_5", "V5", "V4_5PLUS", "V4_5ALL", "V4_5", "V4",
];
const SUNO_DEFAULT_MODEL: &str = "V6_1";

/// The model to send: the default when none is given; names we used to advertise
/// (V4_5_PLUS, V4_5_ALL) mapped to Suno's spelling; None for anything unknown.
fn suno_model(requested: Option<&str>) -> Option<String> {
    let m = requested.map(str::trim).filter(|m| !m.is_empty()).unwrap_or(SUNO_DEFAULT_MODEL);
    let m = m.to_ascii_uppercase().replace('.', "_");
    let m = match m.as_str() {
        "V4_5_PLUS" => "V4_5PLUS".to_string(),
        "V4_5_ALL" => "V4_5ALL".to_string(),
        _ => m,
    };
    SUNO_MODELS.contains(&m.as_str()).then_some(m)
}

pub async fn generate(
    State(state): State<AppState>,
    extensions: Extensions,
    Json(req): Json<GenerateRequest>,
) -> Result<Json<GenerateResponse>, (StatusCode, String)> {
    let claims = jwt::require_auth(&extensions)
        .map_err(|s| (s, "Authentication required".to_string()))?;

    let api_key = require_api_key(&state.config)?;

    // Input validation (before deducting credits)
    if let Some(ref p) = req.prompt {
        if p.len() > MAX_PROMPT_LEN {
            return Err((StatusCode::BAD_REQUEST, "Prompt too long".to_string()));
        }
    }
    if let Some(ref l) = req.lyrics {
        if l.len() > MAX_LYRICS_LEN {
            return Err((StatusCode::BAD_REQUEST, "Lyrics too long".to_string()));
        }
    }
    if let Some(ref s) = req.style {
        if s.len() > MAX_STYLE_LEN {
            return Err((StatusCode::BAD_REQUEST, "Style too long".to_string()));
        }
    }
    if let Some(ref t) = req.title {
        if t.len() > MAX_TITLE_LEN {
            return Err((StatusCode::BAD_REQUEST, "Title too long".to_string()));
        }
    }

    // Check the model before charging: an unknown name comes back from Suno as "model error".
    let model = suno_model(req.model.as_deref())
        .ok_or((StatusCode::BAD_REQUEST, format!("Unknown model. Use one of: {}", SUNO_MODELS.join(", "))))?;

    // Try legacy credits first, then OutLayer balance ($0.12 = 12 cents)
    let (deduction, paid_from_balance) = deduct_credits_or_balance(&state, claims.user_id, CREDITS_PER_SONG).await?;

    let custom_mode = req.custom_mode.unwrap_or(false);

    let suno_body = if custom_mode {
        serde_json::json!({
            "customMode": true,
            "instrumental": req.instrumental.unwrap_or(false),
            "model": model,
            "prompt": req.lyrics.clone().unwrap_or_default(),
            "style": req.style.clone().unwrap_or_default(),
            "title": req.title.clone().unwrap_or_default(),
            "callBackUrl": "https://api.near.fm/api/suno/callback"
        })
    } else {
        serde_json::json!({
            "customMode": false,
            "instrumental": req.instrumental.unwrap_or(false),
            "model": model,
            "prompt": req.prompt.clone().unwrap_or_default(),
            "callBackUrl": "https://api.near.fm/api/suno/callback"
        })
    };

    tracing::info!(
        "Suno generate request from user {} (custom={})",
        claims.sub,
        custom_mode
    );

    let resp = state
        .suno_client
        .post("https://api.sunoapi.org/api/v1/generate")
        .bearer_auth(api_key)
        .json(&suno_body)
        .send()
        .await
        .map_err(|e| {
            tracing::error!("Suno API request failed: {:?}", e);
            if let Some(ref d) = deduction {
                let db = state.db.clone();
                let d = d.clone();
                let uid = claims.user_id;
                tokio::spawn(async move {
                    refund_credits(&db, uid, &d, "refund_song_generation", "suno_request_error").await;
                });
            }
            if paid_from_balance {
                let db = state.db.clone();
                let uid = claims.user_id;
                let cost = CREDITS_PER_SONG;
                tokio::spawn(async move {
                    refund_balance_deduction(&db, uid, cost, "suno_request_error").await;
                });
            }
            (StatusCode::BAD_GATEWAY, format!("Suno API error: {}", e))
        })?;

    if !resp.status().is_success() {
        let status = resp.status();
        let body = resp.text().await.unwrap_or_default();
        tracing::error!("Suno API returned {}: {}", status, body);
        if paid_from_balance {
            refund_balance_deduction(&state.db, claims.user_id, CREDITS_PER_SONG, "suno_error").await;
        }
        if let Some(ref d) = deduction {
            refund_credits(&state.db, claims.user_id, d, "refund_song_generation", &format!("suno_http_{}", status.as_u16())).await;
        }
        return Err((StatusCode::BAD_GATEWAY, format!("Suno API error: {}", body)));
    }

    let body: serde_json::Value = resp
        .json()
        .await
        .map_err(|e| {
            if let Some(ref d) = deduction {
                let db = state.db.clone();
                let d = d.clone();
                let uid = claims.user_id;
                tokio::spawn(async move {
                    refund_credits(&db, uid, &d, "refund_song_generation", "suno_json_parse_error").await;
                });
            }
            if paid_from_balance {
                let db = state.db.clone();
                let uid = claims.user_id;
                let cost = CREDITS_PER_SONG;
                tokio::spawn(async move {
                    refund_balance_deduction(&db, uid, cost, "suno_json_parse_error").await;
                });
            }
            (StatusCode::BAD_GATEWAY, format!("Invalid Suno response: {}", e))
        })?;

    let task_id = body["data"]["taskId"]
        .as_str()
        .or_else(|| body["taskId"].as_str())
        .unwrap_or_default()
        .to_string();

    if task_id.is_empty() {
        let suno_msg = body["msg"].as_str().unwrap_or("").to_string();
        tracing::error!("No taskId in Suno response: {:?}", body);
        // Alert via Telegram on critical Suno errors (e.g. 429 credits exhausted)
        send_telegram_alert(&state, &format!("Suno API error: {}", if suno_msg.is_empty() { "no taskId" } else { &suno_msg })).await;
        if paid_from_balance {
            refund_balance_deduction(&state.db, claims.user_id, CREDITS_PER_SONG, "suno_error").await;
        }
        if let Some(ref d) = deduction {
            refund_credits(&state.db, claims.user_id, d, "refund_song_generation", "suno_no_task_id").await;
        }
        let user_msg = if !suno_msg.is_empty() {
            suno_msg
        } else {
            "No task ID returned from Suno API".to_string()
        };
        return Err((
            StatusCode::BAD_GATEWAY,
            user_msg,
        ));
    }

    // Log credit usage with task_id reference
    if let Some(ref d) = deduction {
        log_credit_usage(&state.db, claims.user_id, d, "song_generation", &task_id).await;
    }

    // Register task in cache so callback can only update known tasks
    {
        let mut cache = state.suno_cache.write().await;
        cache.insert(
            task_id.clone(),
            SunoTaskData {
                status: "PENDING".to_string(),
                suno_data: None,
                created_at: Some(Instant::now()),
            },
        );
        prune_cache(&mut cache, 500);
    }

    Ok(Json(GenerateResponse { task_id }))
}

/// GET /api/suno/status?taskId=... — check generation status
pub async fn status(
    State(state): State<AppState>,
    extensions: Extensions,
    Query(params): Query<StatusQuery>,
) -> Result<Json<StatusResponse>, (StatusCode, String)> {
    jwt::require_auth(&extensions)
        .map_err(|s| (s, "Authentication required".to_string()))?;

    // First check in-memory cache (populated by callback)
    {
        let cache = state.suno_cache.read().await;
        if let Some(task_data) = cache.get(&params.task_id) {
            let songs = parse_suno_songs(task_data.suno_data.as_deref());
            tracing::debug!(
                "Suno status: task={} status={} cached_songs={} parsed_songs={}",
                params.task_id,
                task_data.status,
                task_data.suno_data.as_ref().map(|v| v.len()).unwrap_or(0),
                songs.len()
            );
            // A success status with no songs means the callback data was lost
            // (e.g. failed to parse) — fall through and poll Suno directly
            // instead of returning a permanently empty result.
            if !(songs.is_empty() && task_data.status.contains("SUCCESS")) {
                return Ok(Json(StatusResponse {
                    status: task_data.status.clone(),
                    songs,
                }));
            }
        }
    }

    // Fallback: poll Suno API directly
    let api_key = require_api_key(&state.config)?;

    let resp = state
        .http_client
        .get("https://api.sunoapi.org/api/v1/generate/record-info")
        .bearer_auth(api_key)
        .query(&[("taskId", &params.task_id)])
        .send()
        .await
        .map_err(|e| (StatusCode::BAD_GATEWAY, format!("Suno API error: {}", e)))?;

    if !resp.status().is_success() {
        let body = resp.text().await.unwrap_or_default();
        return Err((StatusCode::BAD_GATEWAY, format!("Suno API error: {}", body)));
    }

    let body: serde_json::Value = resp
        .json()
        .await
        .map_err(|e| (StatusCode::BAD_GATEWAY, format!("Invalid Suno response: {}", e)))?;

    let status_str = body["data"]["status"]
        .as_str()
        .unwrap_or("PENDING")
        .to_string();

    let suno_data: Option<Vec<SunoSongData>> = body["data"]["sunoData"]
        .as_array()
        .map(|arr| arr.iter().map(song_from_value).collect());

    let songs = parse_suno_songs(suno_data.as_deref());

    // Repair the cache so subsequent status/download calls see the songs
    if !songs.is_empty() {
        let mut cache = state.suno_cache.write().await;
        let entry = cache
            .entry(params.task_id.clone())
            .or_insert_with(|| SunoTaskData {
                status: status_str.clone(),
                suno_data: None,
                created_at: Some(Instant::now()),
            });
        entry.status = status_str.clone();
        entry.suno_data = suno_data;
    }

    Ok(Json(StatusResponse {
        status: status_str,
        songs,
    }))
}

/// GET /api/suno/credits — check remaining credits (admin only)
pub async fn credits(
    State(state): State<AppState>,
    extensions: Extensions,
) -> Result<Json<CreditsResponse>, (StatusCode, String)> {
    jwt::require_admin(&extensions)
        .map_err(|s| (s, "Admin access required".to_string()))?;

    let api_key = require_api_key(&state.config)?;

    let resp = state
        .http_client
        .get("https://api.sunoapi.org/api/v1/generate/credit")
        .bearer_auth(api_key)
        .send()
        .await
        .map_err(|e| (StatusCode::BAD_GATEWAY, format!("Suno API error: {}", e)))?;

    let body: serde_json::Value = resp
        .json()
        .await
        .map_err(|e| (StatusCode::BAD_GATEWAY, format!("Invalid response: {}", e)))?;

    let credits = body["data"].as_i64().unwrap_or(0);

    Ok(Json(CreditsResponse { credits }))
}

/// POST /api/suno/callback — webhook callback from Suno API
pub async fn callback(
    State(state): State<AppState>,
    Json(payload): Json<serde_json::Value>,
) -> Result<StatusCode, (StatusCode, String)> {
    tracing::info!("Suno callback raw payload: {}", payload);

    // Callback structure: { "code": 200, "data": { "callbackType": "complete", "task_id": "...", "data": [...] } }
    let data = &payload["data"];

    let task_id = data["task_id"]
        .as_str()
        .or_else(|| data["taskId"].as_str())
        .or_else(|| payload["task_id"].as_str())
        .or_else(|| payload["taskId"].as_str())
        .unwrap_or("")
        .to_string();

    if task_id.is_empty() {
        tracing::warn!("Suno callback without task_id");
        return Ok(StatusCode::OK);
    }

    // Check if Suno returned an error (code != 200)
    let suno_code = payload["code"].as_i64().unwrap_or(200);
    let error_msg = payload["msg"].as_str().unwrap_or("");

    let status_str = if suno_code != 200 {
        tracing::warn!("Suno callback error: code={} msg={}", suno_code, error_msg);
        format!("ERROR: {}", if error_msg.is_empty() { "Generation failed" } else { error_msg })
    } else {
        // callbackType: "text" | "first" | "complete"
        let callback_type = data["callbackType"]
            .as_str()
            .unwrap_or("unknown");

        match callback_type {
            "complete" => "SUCCESS".to_string(),
            "first" => "FIRST_SUCCESS".to_string(),
            "text" => "TEXT_SUCCESS".to_string(),
            other => other.to_uppercase(),
        }
    };

    // Song data is in data.data (array of song objects)
    let suno_data: Option<Vec<SunoSongData>> = data["data"]
        .as_array()
        .or_else(|| payload["sunoData"].as_array())
        .map(|arr| arr.iter().map(song_from_value).collect::<Vec<_>>())
        .filter(|v| !v.is_empty());

    // Only accept callbacks for tasks we initiated
    let mut cache = state.suno_cache.write().await;
    if !cache.contains_key(&task_id) {
        tracing::warn!("Suno callback for unknown task_id: {}", task_id);
        return Ok(StatusCode::OK);
    }

    tracing::info!(
        "Suno callback: task={} status={} songs_count={}",
        task_id,
        status_str,
        suno_data.as_ref().map(|v| v.len()).unwrap_or(0)
    );

    // Refund credits if Suno returned an error
    if suno_code != 200 {
        let db = state.db.clone();
        let tid = task_id.clone();
        tokio::spawn(async move {
            // Find the credit_usage record for this task and refund
            let row: Option<(i32, i32, i32)> = sqlx::query_as(
                "SELECT user_id, from_daily, from_purchased FROM credit_usage WHERE reference_id = $1 AND action = 'song_generation' LIMIT 1"
            )
            .bind(&tid)
            .fetch_optional(&db)
            .await
            .ok()
            .flatten();

            if let Some((user_id, from_daily, from_purchased)) = row {
                // Atomically insert refund record (skip if already refunded)
                let inserted = sqlx::query(
                    "INSERT INTO credit_usage (user_id, credits_spent, from_daily, from_purchased, action, reference_id) \
                     SELECT $1, $2, $3, $4, $5, $6 \
                     WHERE NOT EXISTS (SELECT 1 FROM credit_usage WHERE reference_id = $6 AND action = 'refund_song_generation')"
                )
                .bind(user_id)
                .bind(-(from_daily + from_purchased))
                .bind(-from_daily)
                .bind(-from_purchased)
                .bind("refund_song_generation")
                .bind(&tid)
                .execute(&db)
                .await;

                if inserted.as_ref().map(|r| r.rows_affected()).unwrap_or(0) > 0 {
                    // Refund daily and purchased credits
                    if from_daily > 0 {
                        let _ = sqlx::query(
                            "UPDATE users SET daily_credits_used = GREATEST(daily_credits_used - $1, 0) WHERE id = $2"
                        )
                        .bind(from_daily)
                        .bind(user_id)
                        .execute(&db)
                        .await;
                    }
                    if from_purchased > 0 {
                        let _ = sqlx::query(
                            "UPDATE users SET credit_balance = credit_balance + $1 WHERE id = $2"
                        )
                        .bind(from_purchased)
                        .bind(user_id)
                        .execute(&db)
                        .await;
                    }
                    tracing::info!("Refunded {} credits for failed task {}", from_daily + from_purchased, tid);
                }
            }
        });
    }

    cache.insert(
        task_id,
        SunoTaskData {
            status: status_str,
            suno_data,
            created_at: Some(Instant::now()),
        },
    );
    prune_cache(&mut cache, 500);

    Ok(StatusCode::OK)
}

/// POST /api/suno/generate-lyrics — generate lyrics via Suno
pub async fn generate_lyrics(
    State(state): State<AppState>,
    extensions: Extensions,
    Json(req): Json<GenerateLyricsRequest>,
) -> Result<Json<GenerateLyricsResponse>, (StatusCode, String)> {
    let claims = jwt::require_auth(&extensions)
        .map_err(|s| (s, "Authentication required".to_string()))?;

    let api_key = require_api_key(&state.config)?;

    if req.prompt.len() > MAX_PROMPT_LEN {
        return Err((StatusCode::BAD_REQUEST, "Prompt too long".to_string()));
    }

    let (deduction, paid_from_balance) = deduct_credits_or_balance(&state, claims.user_id, CREDITS_PER_LYRICS).await?;

    let resp = state
        .suno_client
        .post("https://api.sunoapi.org/api/v1/lyrics")
        .bearer_auth(api_key)
        .json(&serde_json::json!({
            "prompt": req.prompt,
            "callBackUrl": "https://api.near.fm/api/suno/lyrics-callback"
        }))
        .send()
        .await
        .map_err(|e| {
            if let Some(ref d) = deduction {
                let db = state.db.clone();
                let d = d.clone();
                let uid = claims.user_id;
                tokio::spawn(async move {
                    refund_credits(&db, uid, &d, "refund_lyrics_generation", "suno_request_error").await;
                });
            }
            if paid_from_balance {
                let db = state.db.clone();
                let uid = claims.user_id;
                let cost = CREDITS_PER_LYRICS;
                tokio::spawn(async move {
                    refund_balance_deduction(&db, uid, cost, "suno_lyrics_request_error").await;
                });
            }
            (StatusCode::BAD_GATEWAY, format!("Suno API error: {}", e))
        })?;

    if !resp.status().is_success() {
        let body = resp.text().await.unwrap_or_default();
        if paid_from_balance {
            refund_balance_deduction(&state.db, claims.user_id, CREDITS_PER_LYRICS, "suno_lyrics_error").await;
        }
        if let Some(ref d) = deduction {
            refund_credits(&state.db, claims.user_id, d, "refund_lyrics_generation", "suno_lyrics_error").await;
        }
        return Err((StatusCode::BAD_GATEWAY, format!("Suno API error: {}", body)));
    }

    let body: serde_json::Value = resp.json().await.map_err(|e| {
        if let Some(ref d) = deduction {
            let db = state.db.clone();
            let d = d.clone();
            let uid = claims.user_id;
            tokio::spawn(async move {
                refund_credits(&db, uid, &d, "refund_lyrics_generation", "suno_json_parse_error").await;
            });
        }
        if paid_from_balance {
            let db = state.db.clone();
            let uid = claims.user_id;
            let cost = CREDITS_PER_LYRICS;
            tokio::spawn(async move {
                refund_balance_deduction(&db, uid, cost, "suno_lyrics_json_parse_error").await;
            });
        }
        (StatusCode::BAD_GATEWAY, format!("Invalid Suno response: {}", e))
    })?;

    let task_id = body["data"]["taskId"]
        .as_str()
        .or_else(|| body["taskId"].as_str())
        .unwrap_or_default()
        .to_string();

    if let Some(ref d) = deduction {
        log_credit_usage(&state.db, claims.user_id, d, "lyrics_generation", &task_id).await;
    }

    // Register in lyrics cache so callback is validated
    {
        let mut cache = state.suno_lyrics_cache.write().await;
        cache.insert(
            task_id.clone(),
            SunoLyricsCallbackData {
                title: None,
                text: None,
                status: Some("PENDING".to_string()),
            },
        );
    }

    Ok(Json(GenerateLyricsResponse { task_id }))
}

/// GET /api/suno/lyrics-status?taskId=... — poll lyrics generation
pub async fn lyrics_status(
    State(state): State<AppState>,
    extensions: Extensions,
    Query(params): Query<LyricsStatusQuery>,
) -> Result<Json<LyricsStatusResponse>, (StatusCode, String)> {
    jwt::require_auth(&extensions)
        .map_err(|s| (s, "Authentication required".to_string()))?;

    // Check in-memory cache first
    {
        let cache = state.suno_lyrics_cache.read().await;
        if let Some(data) = cache.get(&params.task_id) {
            let status = data.status.clone().unwrap_or_else(|| "PENDING".to_string());
            // Only return from cache if completed (has text)
            if data.text.is_some() {
                return Ok(Json(LyricsStatusResponse {
                    status: "SUCCESS".to_string(),
                    title: data.title.clone(),
                    text: data.text.clone(),
                }));
            }
            // If PENDING in cache, fall through to poll Suno
            if status == "PENDING" {
                // fall through
            } else {
                return Ok(Json(LyricsStatusResponse {
                    status,
                    title: data.title.clone(),
                    text: data.text.clone(),
                }));
            }
        }
    }

    // Fallback: poll Suno API
    let api_key = require_api_key(&state.config)?;

    let resp = state
        .http_client
        .get("https://api.sunoapi.org/api/v1/lyrics/record-info")
        .bearer_auth(api_key)
        .query(&[("taskId", &params.task_id)])
        .send()
        .await
        .map_err(|e| (StatusCode::BAD_GATEWAY, format!("Suno API error: {}", e)))?;

    let body: serde_json::Value = resp
        .json()
        .await
        .map_err(|e| (StatusCode::BAD_GATEWAY, format!("Invalid response: {}", e)))?;

    let status = body["data"]["status"]
        .as_str()
        .unwrap_or("PENDING")
        .to_string();
    let title = body["data"]["title"].as_str().map(|s| s.to_string());
    let text = body["data"]["text"].as_str().map(|s| s.to_string());

    Ok(Json(LyricsStatusResponse { status, title, text }))
}

/// GET /api/suno/download?taskId=...&songIndex=0&type=audio — download audio/image from cached task
pub async fn download(
    State(state): State<AppState>,
    extensions: Extensions,
    Query(params): Query<DownloadQuery>,
) -> Result<axum::response::Response, (StatusCode, String)> {
    use axum::response::IntoResponse;

    jwt::require_auth(&extensions)
        .map_err(|s| (s, "Authentication required".to_string()))?;

    // Look up the URLs from cached task data
    let urls = {
        let cache = state.suno_cache.read().await;
        let task = cache.get(&params.task_id).ok_or_else(|| {
            (StatusCode::NOT_FOUND, "Task not found".to_string())
        })?;
        let songs = task.suno_data.as_ref().ok_or_else(|| {
            (StatusCode::NOT_FOUND, "No songs in task".to_string())
        })?;
        let song = songs.get(params.song_index).ok_or_else(|| {
            (StatusCode::NOT_FOUND, "Song index out of range".to_string())
        })?;

        let urls: Vec<String> = match params.r#type.as_str() {
            "image" => [&song.image_url, &song.source_image_url]
                .iter().filter_map(|u| u.as_ref().filter(|s| !s.is_empty()).cloned()).collect(),
            _ => [&song.audio_url, &song.source_audio_url, &song.stream_audio_url]
                .iter().filter_map(|u| u.as_ref().filter(|s| !s.is_empty()).cloned()).collect(),
        };
        if urls.is_empty() {
            return Err((StatusCode::NOT_FOUND, "URL not available".to_string()));
        }
        urls
    };

    // Try each URL until one succeeds (Suno CDN may require Referer to avoid 403)
    let mut last_err = String::new();
    let mut resp = None;
    for url in &urls {
        match state.http_client.get(url)
            .header("Referer", "https://suno.com/")
            .send().await
        {
            Ok(r) if r.status().is_success() => { resp = Some(r); break; }
            Ok(r) => { last_err = format!("{} returned {}", url, r.status()); }
            Err(e) => { last_err = format!("{}: {}", url, e); }
        }
    }
    let resp = resp.ok_or_else(|| {
        tracing::warn!("All download URLs failed: {}", last_err);
        (StatusCode::BAD_GATEWAY, "Failed to download file".to_string())
    })?;

    let content_type = resp
        .headers()
        .get("content-type")
        .and_then(|v| v.to_str().ok())
        .unwrap_or("application/octet-stream")
        .to_string();

    let bytes = resp
        .bytes()
        .await
        .map_err(|e| (StatusCode::BAD_GATEWAY, format!("Download failed: {}", e)))?;

    Ok((
        [
            (axum::http::header::CONTENT_TYPE, content_type),
            (axum::http::header::CACHE_CONTROL, "private, max-age=600".to_string()),
        ],
        bytes,
    ).into_response())
}

/// POST /api/suno/lyrics-callback — webhook for lyrics generation
pub async fn lyrics_callback(
    State(state): State<AppState>,
    Json(payload): Json<SunoCallbackPayload>,
) -> Result<StatusCode, (StatusCode, String)> {
    let task_id = match &payload.task_id {
        Some(id) if !id.is_empty() => id.clone(),
        _ => return Ok(StatusCode::OK),
    };

    // Only accept callbacks for tasks we initiated
    let mut cache = state.suno_lyrics_cache.write().await;
    if !cache.contains_key(&task_id) {
        tracing::warn!("Suno lyrics callback for unknown task_id: {}", task_id);
        return Ok(StatusCode::OK);
    }

    if let Some(data) = payload.data {
        tracing::info!("Suno lyrics callback: task={}", task_id);
        cache.insert(task_id, data);

        // Simple size limit
        if cache.len() > 500 {
            let keys: Vec<String> = cache
                .keys()
                .take(100)
                .cloned()
                .collect();
            for key in keys {
                cache.remove(&key);
            }
        }
    }

    Ok(StatusCode::OK)
}

/// Send alert to Telegram (non-blocking, fire-and-forget)
async fn send_telegram_alert(state: &AppState, message: &str) {
    let token = match &state.config.telegram_bot_token {
        Some(t) => t.clone(),
        None => return,
    };
    let chat_id = match &state.config.telegram_chat_id {
        Some(c) => c.clone(),
        None => return,
    };
    let client = state.http_client.clone();
    let text = format!("near.fm alert: {}", message);
    tokio::spawn(async move {
        let _ = client
            .post(format!("https://api.telegram.org/bot{}/sendMessage", token))
            .json(&serde_json::json!({ "chat_id": chat_id, "text": text }))
            .send()
            .await;
    });
}
