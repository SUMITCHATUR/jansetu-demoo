/**
 * Decide how an outgoing intake chat message should be dispatched.
 *
 * After a successful registration the backend consumes the intake session
 * (single-use confirmation), so any further chat message begins a NEW
 * complaint: it must use a fresh session with no carried-over history.
 * Otherwise the consumed session_id would be rejected with 409 and the
 * previous grievance's registration state could bleed into the new complaint.
 */
export function resolveIntakeDispatch({ turns = [], sessionId = null, created = null } = {}) {
  const startNewComplaint = Boolean(created)
  const effectiveTurns = startNewComplaint ? [] : turns
  return {
    startNewComplaint,
    sessionId: startNewComplaint ? null : sessionId,
    conversationHistory: effectiveTurns.map((turn) => ({
      role: turn.role,
      content: turn.content,
    })),
    nextTurns: effectiveTurns,
  }
}
