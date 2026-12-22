// The one plain on-off control: dark colours. Its knob squashes while pressed.
import "./controls.css";

export interface DarkSwitchProps {
  dark: boolean;
  onChange: (dark: boolean) => void;
}

export function DarkSwitch({ dark, onChange }: DarkSwitchProps) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={dark}
      className="pgx-switch"
      onClick={() => {
        onChange(!dark);
      }}
    >
      <span className="pgx-switch__track" aria-hidden="true">
        <span className="pgx-switch__knob" />
      </span>
      Dark
    </button>
  );
}
