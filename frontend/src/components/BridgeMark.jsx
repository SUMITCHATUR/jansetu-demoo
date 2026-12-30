export function BridgeMark({ className }) {
  return (
    <span className={className} aria-hidden="true">
      <svg viewBox="0 0 32 32" focusable="false">
        <path d="M4 23h24M7 23v5m18-5v5M7 23c1-7.5 4-12 9-12s8 4.5 9 12" />
        <circle cx="4" cy="23" r="1.5" />
        <circle cx="28" cy="23" r="1.5" />
      </svg>
    </span>
  )
}
