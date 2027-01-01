import type { ApprovalLogin } from '../../../../../packages/contracts-ts/src';
import type { ApprovalItem } from '@/contracts/types';
import { approvalModeFields, type ApprovalModeFields } from '@/shared/api/singleOperator';
import { generateCodeChallenge, generateCodeVerifier, generateState } from './pkce';
import { authConfig } from './session';

/**
 * The separate login for one approval. The server decides what it asks for, and its one-use value ties the login to
 * one request. It never becomes the portal's session: the token stays with the confirmation page that received it.
 */
export const APPROVAL_CALLBACK_PATH = '/approval-callback';
export const APPROVAL_STORAGE_KEY = 'saintvision.approval.transaction';
/** The containment panel opens this request again after the next portal login. */
export const APPROVED_CONTAINMENT_KEY = 'saintvision.approval.containment';
const MAX_AGE_MS = 600_000;

export type ApprovalTarget =
  | { kind: 'run'; item: ApprovalItem }
  | { kind: 'containment'; approvalId: string }
  | { kind: 'git'; projectId: string; operationId: string }
  | { kind: 'document'; documentId: string }
  | { kind: 'measurement'; measurementId: string };

/** Only what ties the run to the request goes along; its command and files are read again after the login. */
export function runTarget(item: ApprovalItem & ApprovalModeFields): Extract<ApprovalTarget, { kind: 'run' }> {
  const { id, projectId, runId, actionDigest, boundRunVersion, requestedBy, requiredApprovals, policyReason, expiresAt, status } = item;
  return { kind: 'run', item: {
    id, projectId, runId, actionDigest, boundRunVersion, requestedBy, requiredApprovals, policyReason, expiresAt, status,
    ...approvalModeFields(item),
  } };
}

/** What was on the screen before the login; the page after the login shows the same or nothing. */
export interface ApprovalIntent {
  target: ApprovalTarget;
  requestId?: string;
  digest?: string;
}

export interface ApprovalTransaction extends ApprovalIntent {
  nonce: string;
  /** The confirmation value ends here, also when the request itself lasts longer. */
  confirmBy: string;
  state: string;
  verifier: string;
  redirectUri: string;
  tokenUrl: string;
  createdAt: number;
}

export type TakenApprovalLogin = ApprovalTransaction & { code: string };

const FIXED = {
  client_id: 'sv-approval', scope: 'openid inv.api', prompt: 'login', max_age: 300,
  response_type: 'code', code_challenge_method: 'S256',
} as const;

function checkedLogin(login: ApprovalLogin | undefined, nonce: string): ApprovalLogin {
  const names = [...Object.keys(FIXED), 'nonce', 'redirect_uri'].sort();
  if (!login || Object.keys(login).sort().join() !== names.join() ||
      Object.entries(FIXED).some(([name, value]) => login[name as keyof ApprovalLogin] !== value) ||
      !/^[A-Za-z0-9_-]{43}$/.test(nonce) || login.nonce !== nonce ||
      login.redirect_uri !== window.location.origin + APPROVAL_CALLBACK_PATH) {
    throw new Error('서버가 준 승인 로그인 값이 약속과 달라 로그인을 시작하지 않았습니다.');
  }
  return login;
}

/** Where to send the browser. Only what the server gave is sent, with a fresh state and code challenge. */
export async function approvalLoginUrl(
  intent: ApprovalIntent, answer: { nonce: string; expiresAt: string; login?: ApprovalLogin },
): Promise<string> {
  const login = checkedLogin(answer.login, answer.nonce);
  if (!Number.isFinite(Date.parse(answer.expiresAt))) throw new Error('승인 확인 시간이 올바르지 않습니다.');
  const config = authConfig();
  const verifier = generateCodeVerifier();
  const state = generateState();
  const url = new URL(config.idpAuthorizeUrl);
  for (const [name, value] of Object.entries(login)) url.searchParams.set(name, String(value));
  url.searchParams.set('state', state);
  url.searchParams.set('code_challenge', await generateCodeChallenge(verifier));
  const transaction: ApprovalTransaction = {
    target: intent.target, requestId: intent.requestId, digest: intent.digest,
    nonce: login.nonce, confirmBy: answer.expiresAt, state, verifier,
    redirectUri: login.redirect_uri, tokenUrl: config.idpTokenUrl, createdAt: Date.now(),
  };
  try { sessionStorage.setItem(APPROVAL_STORAGE_KEY, JSON.stringify(transaction)); } catch { throw new Error(NO_STORAGE); }
  return url.href;
}

/** Leaves the portal for the login; its own session ends with the page. */
export async function goToApprovalLogin(...args: Parameters<typeof approvalLoginUrl>): Promise<void> {
  window.location.assign(await approvalLoginUrl(...args));
}

export const isApprovalCallback = () => window.location.pathname === APPROVAL_CALLBACK_PATH;

const NO_STORAGE = '브라우저가 이 사이트의 저장소를 막아 승인 로그인을 할 수 없습니다. 브라우저 설정에서 이 사이트의 데이터 저장을 허용한 뒤 다시 하세요.';

/** A browser that keeps nothing for this site has nothing to forget, and the portal has to open all the same. */
function forgetApprovalLogin(): void {
  try { sessionStorage.removeItem(APPROVAL_STORAGE_KEY); } catch { /* Nothing was kept. */ }
}

/**
 * For every other page: whoever is back in the portal without finishing the login gave it up, so its verifier goes.
 * The back button may also bring the portal back from memory, without loading it again.
 */
export function dropUnfinishedApprovalLogin(): void {
  forgetApprovalLogin();
  window.addEventListener('pageshow', (event) => { if (event.persisted) forgetApprovalLogin(); });
}

const AGAIN = '포털로 돌아가 승인 로그인을 처음부터 다시 하세요.';

/** Says nothing about the request: it may well have been approved on this page before. */
export class UsedApprovalLoginError extends Error {}

/** Takes the returned login once: a reload or the back button finds neither the code nor what it was for. */
export function takeApprovalLogin(): TakenApprovalLogin {
  const params = new URLSearchParams(window.location.search);
  window.history.replaceState({}, '', APPROVAL_CALLBACK_PATH); // First, so that no failure leaves the code in the address.
  let saved: string | null;
  try { saved = sessionStorage.getItem(APPROVAL_STORAGE_KEY); } catch { throw new Error(NO_STORAGE); }
  forgetApprovalLogin();
  let tx: ApprovalTransaction | null = null;
  try { tx = JSON.parse(saved ?? 'null') as ApprovalTransaction | null; } catch { /* Nothing usable was kept. */ }
  if (!tx) throw new UsedApprovalLoginError('이 승인 로그인은 이미 쓰였거나 시작한 기록이 없습니다. 포털에 다시 로그인해 요청의 상태를 확인하세요. 승인되지 않았다면 승인 로그인을 처음부터 다시 하세요.');
  const age = Date.now() - tx.createdAt;
  if (!tx.state || params.getAll('state').length !== 1 || params.get('state') !== tx.state || !(age >= 0 && age <= MAX_AGE_MS) ||
      tx.tokenUrl !== authConfig().idpTokenUrl || tx.redirectUri !== window.location.origin + APPROVAL_CALLBACK_PATH) {
    throw new Error(`시작한 승인 로그인과 맞지 않습니다. ${AGAIN}`);
  }
  const code = params.get('code');
  if (params.has('error') || params.getAll('code').length !== 1 || !code) {
    throw new Error(`승인 로그인을 마치지 못했습니다. ${AGAIN}`);
  }
  return { ...tx, code };
}

/** The server checks who logged in, how and for which request; this page only passes the token on. */
export async function exchangeApprovalCode(tx: TakenApprovalLogin): Promise<string> {
  const response = await fetch(tx.tokenUrl, {
    method: 'POST', credentials: 'omit', redirect: 'error', cache: 'no-store',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body: new URLSearchParams({
      grant_type: 'authorization_code', code: tx.code, code_verifier: tx.verifier,
      client_id: FIXED.client_id, redirect_uri: tx.redirectUri,
    }),
  }).catch(() => null);
  const result = response?.ok ? await response.json().catch(() => null) : null;
  if (typeof result?.access_token !== 'string' || !result.access_token || String(result.token_type).toLowerCase() !== 'bearer') {
    throw new Error(`승인 로그인 결과를 받지 못했습니다. ${AGAIN}`);
  }
  return result.access_token;
}
