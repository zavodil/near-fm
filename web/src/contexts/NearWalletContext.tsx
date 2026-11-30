"use client";

import React, {
  createContext,
  useContext,
  useEffect,
  useState,
  useCallback,
  useRef,
  type ReactNode,
} from "react";
import type { NearConnector, NearWalletBase } from "@hot-labs/near-connect";
import { KeyPair, type KeyPairString } from "@near-js/crypto";
import { KeyPairSigner } from "@near-js/signers";
import { JsonRpcProvider } from "@near-js/providers";
import { actionCreators, createTransaction } from "@near-js/transactions";
import { baseDecode } from "@near-js/utils";

import { verifyAuth, linkWallet as linkWalletApi } from "@/lib/api";

const CONTRACT_ID =
  process.env.NEXT_PUBLIC_CONTRACT_ID || "near-fm.testnet";
const NETWORK =
  (process.env.NEXT_PUBLIC_NEAR_NETWORK as "testnet" | "mainnet") || "testnet";

const RPC_URL = NETWORK === "mainnet"
  ? "https://rpc.mainnet.fastnear.com"
  : "https://rpc.testnet.fastnear.com";

// Minimum allowance before warning (0.05 NEAR)
const MIN_ALLOWANCE = BigInt("50000000000000000000000");
// Allowance of the session key the wallet adds at sign-in (0.25 NEAR), as before.
const SESSION_KEY_ALLOWANCE = "250000000000000000000000";

// The session key: a function-call key for CONTRACT_ID that this site holds, so
// zero-deposit calls to the contract (votes, FastFS chunks, ...) need no wallet round
// trip. The wallet adds it on-chain during sign-in (near-connect addFunctionCallKey).
const SESSION_KEY_STORAGE = `nearfm_session_key:${NETWORK}`;

type AuthAction = "sign_in" | "link_wallet";

interface SessionKey {
  accountId: string;
  keyPair: KeyPair;
}

function loadSessionKey(): SessionKey | null {
  try {
    const raw = localStorage.getItem(SESSION_KEY_STORAGE);
    if (!raw) return null;
    const { accountId, secretKey } = JSON.parse(raw);
    return { accountId, keyPair: KeyPair.fromString(secretKey as KeyPairString) };
  } catch {
    return null;
  }
}

function saveSessionKey(accountId: string, keyPair: KeyPair) {
  localStorage.setItem(SESSION_KEY_STORAGE, JSON.stringify({ accountId, secretKey: keyPair.toString() }));
}

function clearSessionKey() {
  localStorage.removeItem(SESSION_KEY_STORAGE);
}

function authMessage(action: AuthAction) {
  const nonce = new Uint8Array(32);
  crypto.getRandomValues(nonce);
  const message = JSON.stringify({
    action,
    domain: "near.fm",
    version: 1,
    timestamp: Date.now(),
  });
  return { message, nonce, recipient: CONTRACT_ID };
}

function authPayload(
  signed: { accountId: string; publicKey: string; signature: string },
  accId: string,
  msg: ReturnType<typeof authMessage>,
) {
  return {
    account_id: signed.accountId || accId,
    public_key: signed.publicKey,
    signature: signed.signature,
    message: msg.message,
    nonce: Array.from(msg.nonce),
    recipient: msg.recipient,
  };
}

interface NearWalletContextType {
  connector: NearConnector | null;
  accountId: string | null;
  wallet: NearWalletBase | null;
  loading: boolean;
  signInPending: boolean;
  lowAllowance: boolean;
  keyAllowanceNear: string | null;
  connectWallet: () => void;
  connectAndSignIn: () => void;
  disconnectWallet: () => Promise<void>;
  reconnectWallet: () => Promise<void>;
  completeSignIn: () => Promise<boolean>;
  linkWallet: () => Promise<boolean>;
  callFunction: (params: {
    contractId: string;
    method: string;
    args: Record<string, unknown> | Uint8Array;
    gas?: string;
    deposit?: string;
  }) => Promise<string>;
  callBatch: (txns: Array<{
    contractId: string;
    method: string;
    args: Record<string, unknown>;
    gas?: string;
    deposit?: string;
  }>) => Promise<unknown>;
  viewMethod: (params: {
    contractId: string;
    method: string;
    args: Record<string, unknown>;
  }) => Promise<unknown>;
}

const NearWalletContext = createContext<NearWalletContextType>({
  connector: null,
  accountId: null,
  wallet: null,
  loading: true,
  signInPending: false,
  lowAllowance: false,
  keyAllowanceNear: null,
  connectWallet: () => {},
  connectAndSignIn: () => {},
  disconnectWallet: async () => {},
  reconnectWallet: async () => {},
  completeSignIn: async () => false,
  linkWallet: async () => false,
  callFunction: async () => "",
  callBatch: async () => {},
  viewMethod: async () => null,
});

export function NearWalletProvider({ children }: { children: ReactNode }) {
  const [connector, setConnector] = useState<NearConnector | null>(null);
  const [accountId, setAccountId] = useState<string | null>(null);
  const [wallet, setWallet] = useState<NearWalletBase | null>(null);
  const [loading, setLoading] = useState(true);
  const [signInPending, setSignInPending] = useState(false);
  const [lowAllowance, setLowAllowance] = useState(false);
  const [keyAllowanceNear, setKeyAllowanceNear] = useState<string | null>(null);

  const providerRef = useRef<JsonRpcProvider | null>(null);
  const lastNonceRef = useRef<bigint>(BigInt(0));

  const getProvider = () => {
    if (!providerRef.current) providerRef.current = new JsonRpcProvider({ url: RPC_URL });
    return providerRef.current;
  };

  // Allowance left on our session key, if it is on-chain.
  const checkAllowance = useCallback(async (accId: string) => {
    const session = loadSessionKey();
    if (!session || session.accountId !== accId) {
      setLowAllowance(false);
      setKeyAllowanceNear(null);
      return;
    }
    try {
      const key = await getProvider().viewAccessKey(accId, session.keyPair.getPublicKey());
      const perm = key.permission as { FunctionCall?: { allowance?: string | null } } | "FullAccess";
      if (perm === "FullAccess" || !perm.FunctionCall) return;
      const raw = perm.FunctionCall.allowance;
      if (raw == null) {
        setLowAllowance(false);
        setKeyAllowanceNear(null);
        return;
      }
      const allowance = BigInt(raw);
      setLowAllowance(allowance < MIN_ALLOWANCE);
      const nearVal = Number(allowance) / 1e24;
      setKeyAllowanceNear(nearVal < 0.001 ? "<0.001" : nearVal.toFixed(3));
    } catch (e) {
      // Key not on-chain (removed in the wallet, or wallet didn't add it): calls fall back to the wallet.
      console.warn("Session key not found on-chain:", e);
      setLowAllowance(false);
      setKeyAllowanceNear(null);
    }
  }, []);

  const applyConnected = useCallback((w: NearWalletBase, accId: string) => {
    setWallet(w);
    setAccountId(accId);
    checkAllowance(accId);
  }, [checkAllowance]);

  useEffect(() => {
    let cancelled = false;
    const init = async () => {
      // near-connect touches window/IndexedDB on construction: load it on the client only.
      const { NearConnector } = await import("@hot-labs/near-connect");
      const conn = new NearConnector({
        network: NETWORK,
        footerBranding: null,
      });

      conn.on("wallet:signOut", () => {
        setAccountId(null);
        setWallet(null);
        setLowAllowance(false);
        setKeyAllowanceNear(null);
      });

      if (cancelled) return;
      setConnector(conn);

      try {
        const { wallet: w, accounts } = await conn.getConnectedWallet();
        if (!cancelled && accounts[0]) applyConnected(w, accounts[0].accountId);
      } catch {
        // Not connected.
      }
      if (!cancelled) setLoading(false);
    };
    init().catch((e) => {
      console.error("NEAR wallet init failed:", e);
      setLoading(false);
    });
    return () => { cancelled = true; };
  }, [applyConnected]);

  // Pick a wallet and sign in, in one trip to the wallet: the wallet adds our session
  // key and signs the NEP-413 message for the API (sign-in or wallet link).
  const connectWith = useCallback(async (action: AuthAction | null): Promise<boolean> => {
    if (!connector) return false;
    const keyPair = KeyPair.fromRandom("ed25519");
    const msg = action ? authMessage(action) : null;

    // With signMessageParams the wallet returns the signed message in this event,
    // emitted before connect() resolves.
    let signedDuringConnect: { accountId: string; publicKey: string; signature: string } | null = null;
    const onSigned = (e: { accounts: Array<{ signedMessage?: { accountId: string; publicKey: string; signature: string } }> }) => {
      signedDuringConnect = e.accounts[0]?.signedMessage ?? null;
    };
    if (msg) connector.on("wallet:signInAndSignMessage", onSigned);

    let w: NearWalletBase;
    try {
      w = await connector.connect({
        addFunctionCallKey: {
          contractId: CONTRACT_ID,
          publicKey: keyPair.getPublicKey().toString(),
          allowMethods: { anyMethod: true },
          gasAllowance: { kind: "limited", amount: SESSION_KEY_ALLOWANCE },
        },
        ...(msg ? { signMessageParams: msg } : {}),
      });
    } catch (e) {
      // User closed the picker or rejected in the wallet.
      console.warn("NEAR wallet connect cancelled:", e);
      return false;
    } finally {
      if (msg) connector.off("wallet:signInAndSignMessage", onSigned);
    }

    const accounts = await w.getAccounts().catch(() => []);
    const accId = accounts[0]?.accountId;
    if (!accId) return false;
    saveSessionKey(accId, keyPair);
    lastNonceRef.current = BigInt(0);
    applyConnected(w, accId);

    if (!msg) return true;
    try {
      const signed = signedDuringConnect
        ?? await w.signMessage({ ...msg, network: NETWORK, signerId: accId });
      const payload = authPayload(signed, accId, msg);
      if (action === "link_wallet") await linkWalletApi(payload);
      else await verifyAuth(payload);
      setSignInPending(false);
      window.dispatchEvent(new Event("nearfm_session_changed"));
      return true;
    } catch (e) {
      console.error("NEAR sign-in failed:", e);
      setSignInPending(true);
      return false;
    }
  }, [connector, applyConnected]);

  // Sign the API message with an already-connected wallet.
  const authWithWallet = useCallback(async (w: NearWalletBase, accId: string, action: AuthAction) => {
    const msg = authMessage(action);
    const signed = await w.signMessage({ ...msg, network: NETWORK, signerId: accId });
    const payload = authPayload(signed, accId, msg);
    if (action === "link_wallet") await linkWalletApi(payload);
    else await verifyAuth(payload);
    setSignInPending(false);
    window.dispatchEvent(new Event("nearfm_session_changed"));
  }, []);

  // Connect wallet without signing in (just wallet connection)
  const connectWallet = useCallback(() => {
    connectWith(null);
  }, [connectWith]);

  // Connect wallet + sign message for API auth (NEAR sign-in flow)
  const connectAndSignIn = useCallback(async () => {
    if (wallet && accountId) {
      try {
        await authWithWallet(wallet, accountId, "sign_in");
      } catch (e) {
        console.error("Re-auth with connected wallet failed:", e);
        setSignInPending(true);
      }
      return;
    }
    await connectWith("sign_in");
  }, [wallet, accountId, authWithWallet, connectWith]);

  // Complete sign in with already-connected wallet (should be called from user gesture)
  const completeSignIn = useCallback(async (): Promise<boolean> => {
    if (!wallet || !accountId) return false;
    try {
      await authWithWallet(wallet, accountId, "sign_in");
      return true;
    } catch (e) {
      console.error("Complete sign-in failed:", e);
      return false;
    }
  }, [wallet, accountId, authWithWallet]);

  // Link NEAR wallet to existing (Google) account
  const linkWallet = useCallback(async (): Promise<boolean> => {
    if (!wallet || !accountId) return connectWith("link_wallet");
    try {
      await authWithWallet(wallet, accountId, "link_wallet");
      return true;
    } catch (e) {
      console.error("Link wallet failed:", e);
      return false;
    }
  }, [wallet, accountId, authWithWallet, connectWith]);

  // Disconnect wallet
  const disconnectWallet = useCallback(async () => {
    if (connector && wallet) {
      await connector.disconnect(wallet).catch((e) => console.warn("Wallet sign-out failed:", e));
    }
    clearSessionKey();
    setAccountId(null);
    setWallet(null);
    setSignInPending(false);
    setLowAllowance(false);
    setKeyAllowanceNear(null);
  }, [connector, wallet]);

  // Reconnect wallet (disconnect + connect again for a fresh session key)
  const reconnectWallet = useCallback(async () => {
    await disconnectWallet();
    await connectWith("sign_in");
  }, [disconnectWallet, connectWith]);

  // Auto-disconnect wallet when user signs out
  useEffect(() => {
    const onSignedOut = () => {
      disconnectWallet().catch(() => {});
    };
    window.addEventListener("nearfm_signed_out", onSignedOut);
    return () => window.removeEventListener("nearfm_signed_out", onSignedOut);
  }, [disconnectWallet]);

  // Sign and send with the session key; returns null when it can't be used.
  const sendWithSessionKey = useCallback(async (params: {
    contractId: string;
    method: string;
    args: Record<string, unknown> | Uint8Array;
    gas: bigint;
  }): Promise<string | null> => {
    const session = loadSessionKey();
    if (!session || !accountId || session.accountId !== accountId) return null;
    const provider = getProvider();
    const publicKey = session.keyPair.getPublicKey();

    let accessKey;
    try {
      accessKey = await provider.viewAccessKey(accountId, publicKey);
    } catch {
      return null; // not on-chain
    }
    const block = await provider.viewBlock({ finality: "final" });
    const onChain = BigInt(accessKey.nonce);
    const nonce = (onChain > lastNonceRef.current ? onChain : lastNonceRef.current) + BigInt(1);
    lastNonceRef.current = nonce;

    const tx = createTransaction(
      accountId,
      publicKey,
      params.contractId,
      nonce,
      [actionCreators.functionCall(params.method, params.args, params.gas, BigInt(0))],
      baseDecode(block.header.hash),
    );
    const [, signedTx] = await new KeyPairSigner(session.keyPair).signTransaction(tx);
    try {
      const outcome = await provider.sendTransaction(signedTx);
      return outcome?.transaction?.hash || "";
    } catch (e: any) {
      const msg = e?.message || String(e);
      if (msg.includes("NotEnoughAllowance") || msg.includes("does not have enough balance")) {
        setLowAllowance(true);
        const err = new Error("Your session key has run out of gas allowance. Please reconnect your wallet.");
        err.name = "NotEnoughAllowance";
        throw err;
      }
      throw e;
    }
  }, [accountId]);

  // callFunction — zero-deposit calls to our contract go through the session key,
  // everything else through the wallet.
  const callFunction = useCallback(
    async (params: {
      contractId: string;
      method: string;
      args: Record<string, unknown> | Uint8Array;
      gas?: string;
      deposit?: string;
    }) => {
      if (!wallet || !accountId) {
        const err = new Error("Please connect your NEAR wallet to perform transactions");
        err.name = "WalletConnectionRequired";
        throw err;
      }
      const gas = BigInt(params.gas || "30000000000000");
      const deposit = BigInt(params.deposit || "0");

      if (params.contractId === CONTRACT_ID && deposit === BigInt(0)) {
        const hash = await sendWithSessionKey({ ...params, gas });
        if (hash !== null) return hash;
      }

      const result = await wallet.signAndSendTransaction({
        network: NETWORK,
        signerId: accountId,
        receiverId: params.contractId,
        actions: [actionCreators.functionCall(params.method, params.args, gas, deposit)],
      });
      return (result as { transaction?: { hash?: string } })?.transaction?.hash || "";
    },
    [wallet, accountId, sendWithSessionKey]
  );

  // Batch multiple transactions in a single wallet popup
  const callBatch = useCallback(
    async (txns: Array<{
      contractId: string;
      method: string;
      args: Record<string, unknown>;
      gas?: string;
      deposit?: string;
    }>) => {
      if (!wallet || !accountId) throw new Error("Please connect your NEAR wallet");

      return await wallet.signAndSendTransactions({
        network: NETWORK,
        signerId: accountId,
        transactions: txns.map((tx) => ({
          receiverId: tx.contractId,
          actions: [
            actionCreators.functionCall(
              tx.method,
              tx.args,
              BigInt(tx.gas || "30000000000000"),
              BigInt(tx.deposit || "0"),
            ),
          ],
        })),
      });
    },
    [wallet, accountId]
  );

  const viewMethod = useCallback(
    async (params: {
      contractId: string;
      method: string;
      args: Record<string, unknown>;
    }) => {
      const argsBase64 = btoa(JSON.stringify(params.args));

      const res = await fetch(RPC_URL, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          jsonrpc: "2.0",
          id: "dontcare",
          method: "query",
          params: {
            request_type: "call_function",
            finality: "final",
            account_id: params.contractId,
            method_name: params.method,
            args_base64: argsBase64,
          },
        }),
      });

      const json = await res.json();
      if (json.error) throw new Error(JSON.stringify(json.error));

      const bytes = json.result.result;
      const str = String.fromCharCode(...bytes);
      return JSON.parse(str);
    },
    []
  );

  return (
    <NearWalletContext.Provider
      value={{
        connector,
        accountId,
        wallet,
        loading,
        signInPending,
        lowAllowance,
        keyAllowanceNear,
        connectWallet,
        connectAndSignIn,
        disconnectWallet,
        reconnectWallet,
        completeSignIn,
        linkWallet,
        callFunction,
        callBatch,
        viewMethod,
      }}
    >
      {children}
    </NearWalletContext.Provider>
  );
}

export function useNearWallet() {
  return useContext(NearWalletContext);
}
