/** The organization and account the server confirmed at login; requests kept in this browser belong to them. */
let owner: string | null = null;

export function setSessionOwner(user: { id: string; tenantId?: string } | null): void {
  owner = user?.id && user.tenantId ? JSON.stringify([user.tenantId, user.id]) : null;
}

/** Null without a confirmed login: then nothing is kept and nothing kept is read. */
export const sessionOwner = (): string | null => owner;
