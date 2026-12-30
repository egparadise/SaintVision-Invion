/** The organization and account the server confirmed at login; requests kept in this browser belong to them. */
let owner: string | null = null;

export function setSessionOwner(user: { id: string; tenantId?: string } | null): void {
  owner = user?.id && user.tenantId ? JSON.stringify([user.tenantId, user.id]) : null;
}

/** Null without a confirmed login: then nothing is kept and nothing kept is read. */
export const sessionOwner = (): string | null => owner;

export class AccountChangedError extends Error {
  constructor() { super('로그인한 계정이 바뀌어 요청을 멈췄습니다. 요청한 계정으로 다시 로그인해 이어서 진행하세요.'); }
}

/** After every wait: what one account began is neither sent nor kept as another. */
export function requireOwner(began: string | null | undefined): void {
  if ((began ?? null) !== owner) throw new AccountChangedError();
}
