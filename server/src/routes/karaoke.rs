//! Karaoke versions of songs: an instrumental track and word-timed lyrics, made by the
//! karaoke-worker service (server/scripts/karaoke) and served by nginx at /karaoke/.
//!
//! Files in KARAOKE_DIR/<uuid>/ are the queue and the state:
//!   request.json  queued (written here, removed by the worker when it finishes)
//!   status.json   {"state": "processing"|"failed", "error"?} (written by the worker)
//!   karaoke.json  ready (written last by the worker)

use axum::{
    extract::{Path, State},
    http::{Extensions, StatusCode},
    Json,
};
use serde::Serialize;

use crate::auth::jwt::require_auth;
use crate::db::models::SongWithUploader;
use crate::AppState;

pub const KARAOKE_DIR: &str = "/app/karaoke";
/// Owner of the files the worker writes (the checkout's user on the host).
const WORKER_UID: u32 = 1000;
const WORKER_GID: u32 = 1000;
/// Longer songs would tie the worker up for too long.
const MAX_DURATION_SECONDS: i32 = 600;
/// Lyrics past this many characters are not a song: matching them to the vocals would
/// tie the worker up for hours.
const MAX_LYRICS_CHARS: usize = 20_000;
/// Karaoke versions a Premium user can make in any 7 days (admins: no limit).
pub const WEEKLY_LIMIT: i64 = 3;

#[derive(Serialize)]
pub struct KaraokeQuota {
    pub limit: i64,
    pub used: i64,
    pub remaining: i64,
    /// When the oldest counted request leaves the 7-day window (only when none remain).
    #[serde(skip_serializing_if = "Option::is_none")]
    pub next_at: Option<chrono::DateTime<chrono::Utc>>,
}

/// The user's requests of the last 7 days that count: their karaoke is ready or still
/// being made. A failed one gives the slot back.
async fn quota(db: &sqlx::PgPool, user_id: i32) -> Result<KaraokeQuota, (StatusCode, String)> {
    let rows: Vec<(String, chrono::DateTime<chrono::Utc>)> = sqlx::query_as(
        "SELECT s.uuid, kr.created_at FROM karaoke_requests kr JOIN songs s ON s.id = kr.song_id
         WHERE kr.user_id = $1 AND kr.created_at > NOW() - INTERVAL '7 days'
         ORDER BY kr.created_at",
    )
    .bind(user_id)
    .fetch_all(db)
    .await
    .map_err(|e| (StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
    let counted: Vec<chrono::DateTime<chrono::Utc>> = rows
        .into_iter()
        .filter(|(uuid, _)| matches!(karaoke_state(uuid).status, "ready" | "queued" | "processing"))
        .map(|(_, at)| at)
        .collect();
    let used = counted.len() as i64;
    let remaining = (WEEKLY_LIMIT - used).max(0);
    let next_at = if remaining == 0 {
        // The slot that frees up first: the one that, once gone, leaves used < limit.
        counted.get((used - WEEKLY_LIMIT) as usize).map(|at| *at + chrono::Duration::days(7))
    } else {
        None
    };
    Ok(KaraokeQuota { limit: WEEKLY_LIMIT, used, remaining, next_at })
}

/// GET /api/me/karaoke-quota — how many karaoke versions the user can still make this week.
pub async fn karaoke_quota(
    State(state): State<AppState>,
    extensions: Extensions,
) -> Result<Json<KaraokeQuota>, (StatusCode, String)> {
    let claims = require_auth(&extensions).map_err(|s| (s, "Authentication required".to_string()))?;
    Ok(Json(quota(&state.db, claims.user_id).await?))
}

#[derive(Serialize)]
pub struct KaraokeStatus {
    /// "none" | "queued" | "processing" | "ready" | "failed"
    pub status: &'static str,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub error: Option<String>,
}

fn valid_uuid(uuid: &str) -> bool {
    uuid.len() == 36
        && uuid.chars().enumerate().all(|(i, c)| {
            if [8, 13, 18, 23].contains(&i) { c == '-' } else { c.is_ascii_hexdigit() && !c.is_ascii_uppercase() }
        })
}

fn song_dir(uuid: &str) -> std::path::PathBuf {
    std::path::Path::new(KARAOKE_DIR).join(uuid)
}

/// Whether the song has a karaoke version, or one queued: its lyrics are then frozen,
/// since the word timings were made from them.
pub fn karaoke_exists_or_pending(uuid: &str) -> bool {
    if !valid_uuid(uuid) {
        return false;
    }
    let dir = song_dir(uuid);
    dir.join("karaoke.json").exists() || dir.join("request.json").exists()
}

pub fn karaoke_state(uuid: &str) -> KaraokeStatus {
    let dir = song_dir(uuid);
    if dir.join("karaoke.json").exists() {
        return KaraokeStatus { status: "ready", error: None };
    }
    if let Ok(raw) = std::fs::read_to_string(dir.join("status.json")) {
        if let Ok(v) = serde_json::from_str::<serde_json::Value>(&raw) {
            let error = v.get("error").and_then(|e| e.as_str()).map(str::to_string);
            match v.get("state").and_then(|s| s.as_str()) {
                Some("processing") => return KaraokeStatus { status: "processing", error: None },
                Some("failed") if !dir.join("request.json").exists() => {
                    return KaraokeStatus { status: "failed", error }
                }
                _ => {}
            }
        }
    }
    if dir.join("request.json").exists() {
        return KaraokeStatus { status: "queued", error: None };
    }
    KaraokeStatus { status: "none", error: None }
}

/// GET /api/karaoke — public: every song with a karaoke version, newest version first.
pub async fn list_karaoke(State(state): State<AppState>) -> Result<Json<Vec<SongWithUploader>>, (StatusCode, String)> {
    let mut ready: Vec<(String, std::time::SystemTime)> = Vec::new();
    if let Ok(entries) = std::fs::read_dir(KARAOKE_DIR) {
        for entry in entries.flatten() {
            let name = entry.file_name().to_string_lossy().to_string();
            if !valid_uuid(&name) {
                continue;
            }
            if let Ok(meta) = std::fs::metadata(entry.path().join("karaoke.json")) {
                ready.push((name, meta.modified().unwrap_or(std::time::UNIX_EPOCH)));
            }
        }
    }
    if ready.is_empty() {
        return Ok(Json(Vec::new()));
    }
    let uuids: Vec<String> = ready.iter().map(|(u, _)| u.clone()).collect();
    let mut songs = sqlx::query_as::<_, SongWithUploader>(
        r#"SELECT s.*,
            u.slug AS uploader_account_id,
            u.account_id AS uploader_near_account_id,
            u.display_name AS uploader_display_name,
            u.reputation_score AS uploader_reputation,
            u.twitter_handle AS uploader_twitter_handle,
            u.is_agent AS uploader_is_agent,
            c.name AS category_name,
            c.slug AS category_slug,
            l.code AS language_code,
            l.name AS language_name,
            (SELECT COUNT(*) FROM comments cm WHERE cm.song_id = s.id AND NOT cm.is_hidden) AS comment_count,
            COALESCE((SELECT json_agg(json_build_object('id', g.id, 'name', g.name, 'slug', g.slug, 'display_order', g.display_order, 'created_at', g.created_at))::text FROM song_genres sg JOIN genres g ON g.id = sg.genre_id WHERE sg.song_id = s.id), '[]') AS genres_json
        FROM songs s
        JOIN users u ON s.uploader_id = u.id
        LEFT JOIN categories c ON s.category_id = c.id
        LEFT JOIN languages l ON s.language_id = l.id
        WHERE s.uuid = ANY($1) AND NOT s.is_deleted AND NOT s.is_hidden"#,
    )
    .bind(&uuids)
    .fetch_all(&state.db)
    .await
    .map_err(|e| (StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
    let made: std::collections::HashMap<String, std::time::SystemTime> = ready.into_iter().collect();
    songs.sort_by(|a, b| made.get(&b.uuid).cmp(&made.get(&a.uuid)));
    Ok(Json(songs))
}

/// GET /api/songs/:uuid/karaoke — public.
pub async fn karaoke_status(Path(uuid): Path<String>) -> Result<Json<KaraokeStatus>, (StatusCode, String)> {
    if !valid_uuid(&uuid) {
        return Err((StatusCode::BAD_REQUEST, "Invalid song id".to_string()));
    }
    Ok(Json(karaoke_state(&uuid)))
}

/// POST /api/songs/:uuid/karaoke — premium users and admins queue a karaoke version.
pub async fn request_karaoke(
    State(state): State<AppState>,
    extensions: Extensions,
    Path(uuid): Path<String>,
) -> Result<Json<KaraokeStatus>, (StatusCode, String)> {
    let claims = require_auth(&extensions).map_err(|s| (s, "Sign in to make a karaoke version".to_string()))?;
    if !valid_uuid(&uuid) {
        return Err((StatusCode::BAD_REQUEST, "Invalid song id".to_string()));
    }

    if !claims.is_admin {
        let is_premium: bool = sqlx::query_scalar(
            "SELECT COALESCE(premium_until > NOW(), FALSE) FROM users WHERE id = $1",
        )
        .bind(claims.user_id)
        .fetch_optional(&state.db)
        .await
        .map_err(|e| (StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?
        .unwrap_or(false);
        if !is_premium {
            return Err((StatusCode::FORBIDDEN, "Karaoke versions are a Premium feature".to_string()));
        }
    }

    let row: Option<(i32, Option<String>, String, Option<i32>)> = sqlx::query_as(
        "SELECT id, lyrics, audio_url, audio_duration_seconds FROM songs
         WHERE uuid = $1 AND NOT is_deleted AND NOT is_hidden AND is_validated",
    )
    .bind(&uuid)
    .fetch_optional(&state.db)
    .await
    .map_err(|e| (StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
    let Some((song_id, lyrics, audio_url, duration)) = row else {
        return Err((StatusCode::NOT_FOUND, "Song not found".to_string()));
    };
    if lyrics.as_deref().map(str::trim).unwrap_or("").is_empty() {
        return Err((StatusCode::UNPROCESSABLE_ENTITY, "This song has no lyrics to sing".to_string()));
    }
    if lyrics.as_deref().map(str::len).unwrap_or(0) > MAX_LYRICS_CHARS {
        return Err((StatusCode::UNPROCESSABLE_ENTITY, "These lyrics are too long for karaoke".to_string()));
    }
    if !(audio_url.starts_with("https://") || audio_url.starts_with("http://")) {
        return Err((StatusCode::UNPROCESSABLE_ENTITY, "This song has no audio".to_string()));
    }
    if duration.unwrap_or(0) > MAX_DURATION_SECONDS {
        return Err((StatusCode::UNPROCESSABLE_ENTITY, "Songs over 10 minutes can't be made into karaoke".to_string()));
    }

    let current = karaoke_state(&uuid);
    if matches!(current.status, "ready" | "queued" | "processing") {
        return Ok(Json(current));
    }

    // Queue it ("none", or a retry after "failed"), within the weekly limit. One request
    // per user at a time (advisory lock until commit), so parallel requests cannot all
    // pass the check before any is recorded.
    let db_err = |e: sqlx::Error| (StatusCode::INTERNAL_SERVER_ERROR, e.to_string());
    let mut tx = state.db.begin().await.map_err(db_err)?;
    sqlx::query("SELECT pg_advisory_xact_lock(7413, $1)")
        .bind(claims.user_id)
        .execute(&mut *tx)
        .await
        .map_err(db_err)?;
    if !claims.is_admin {
        let q = quota(&state.db, claims.user_id).await?;
        if q.remaining == 0 {
            let when = q.next_at.map(|t| format!(" The next one frees up on {}.", t.format("%b %-d, %H:%M UTC"))).unwrap_or_default();
            return Err((
                StatusCode::TOO_MANY_REQUESTS,
                format!("You've made {} karaoke versions this week (the limit).{}", WEEKLY_LIMIT, when),
            ));
        }
    }
    sqlx::query(
        "INSERT INTO karaoke_requests (user_id, song_id) VALUES ($1, $2)
         ON CONFLICT (user_id, song_id) DO UPDATE SET created_at = NOW()",
    )
    .bind(claims.user_id)
    .bind(song_id)
    .execute(&mut *tx)
    .await
    .map_err(db_err)?;
    let dir = song_dir(&uuid);
    let io = |e: std::io::Error| (StatusCode::INTERNAL_SERVER_ERROR, format!("Could not queue karaoke: {}", e));
    std::fs::create_dir_all(&dir).map_err(io)?;
    let _ = std::os::unix::fs::chown(&dir, Some(WORKER_UID), Some(WORKER_GID));
    let _ = std::fs::remove_file(dir.join("status.json"));
    let request = serde_json::json!({
        "song_uuid": uuid,
        "requested_by": claims.user_id,
        "requested_at": chrono::Utc::now().to_rfc3339(),
    });
    let tmp = dir.join(".request.json.tmp");
    std::fs::write(&tmp, request.to_string()).map_err(io)?;
    let _ = std::os::unix::fs::chown(&tmp, Some(WORKER_UID), Some(WORKER_GID));
    std::fs::rename(&tmp, dir.join("request.json")).map_err(io)?;
    tx.commit().await.map_err(db_err)?;

    tracing::info!(%uuid, user_id = claims.user_id, "Karaoke version queued");
    Ok(Json(KaraokeStatus { status: "queued", error: None }))
}
