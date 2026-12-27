/**
 * Pure helpers for "Delete my account" (spec/capabilities/account-deletion.md rule 9, spec/ui.md "More fixes").
 * No React Native imports, so `npm run test:account` can run them under Node.
 */

/** The confirm box must hold exactly DELETE: not "delete", not "DELET", not "DELETE ". */
export function canConfirmDelete(text: string): boolean {
  return text === 'DELETE';
}

/** The one body the endpoint accepts (spec/api.md DELETE /account). */
export const DELETE_ACCOUNT_BODY = { confirm: 'DELETE' } as const;

export const ACCOUNT_DELETED_NOTICE = 'Your account is deleted.';

const FALLBACK: Record<number, string> = {
  401: 'Your sign-in has ended. Please sign in again, then try again.',
  404: 'Account deletion is not ready on our server yet. Please try again later.',
  409: 'Ask AI is still answering. Wait for it to finish, then try again.',
  422: 'We could not check your request. Please try again.',
  500: 'We could not delete your account. Nothing was changed. Please try again.',
  502: 'Your data is deleted, but we could not close your login. Please try again.',
};

/**
 * The plain message to show for a failed delete. Uses the server's own sentence when it sent one as a string
 * (`{"detail": "..."}`); otherwise a fixed sentence for the status; never a raw error body.
 */
export function deleteErrorMessage(err: unknown): string {
  const e = err as { response?: { status?: number; data?: unknown }; code?: string } | null | undefined;
  const status = e?.response?.status;
  let data: unknown = e?.response?.data;
  if (typeof data === 'string') {
    try { data = JSON.parse(data); } catch { data = null; }
  }
  // The server's sentence may come as {"message": "..."}, {"detail": "..."} or {"detail": {"message": "..."}}.
  const obj = data && typeof data === 'object' ? (data as { detail?: unknown; message?: unknown }) : undefined;
  const nested = obj?.detail && typeof obj.detail === 'object' ? (obj.detail as { message?: unknown }).message : undefined;
  const sentence = [obj?.message, obj?.detail, nested].find((v): v is string => typeof v === 'string' && v.trim() !== '');
  // FastAPI's own 404 ("Not Found") and 405 mean the endpoint is not deployed yet: not a sentence for a person.
  if (sentence && status !== 404 && status !== 405 && sentence.length <= 200) {
    return sentence.trim();
  }
  if (status === 405) return FALLBACK[404];
  if (status !== undefined && FALLBACK[status]) return FALLBACK[status];
  if (status !== undefined && status >= 500) return FALLBACK[500];
  return "We couldn't reach our server. Check your connection and try again.";
}
