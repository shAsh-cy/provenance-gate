export interface ToggleProps {
  checked: boolean;
  label: string;
  onChange: (checked: boolean) => void;
}

/** A switch. Space and Enter toggle it (native button behaviour). */
export function Toggle({ checked, label, onChange }: ToggleProps) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      className="toggle"
      onClick={() => {
        onChange(!checked);
      }}
    >
      <span className="toggle__track" aria-hidden="true">
        <span className="toggle__thumb" />
      </span>
      <span>{label}</span>
    </button>
  );
}
