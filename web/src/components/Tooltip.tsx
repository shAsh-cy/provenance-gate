import { useId, type ReactNode } from "react";

/**
 * Shows `content` on hover and on keyboard focus. The trigger must be
 * focusable; the bubble is linked with aria-describedby so screen readers read
 * it too.
 */
export function Tooltip({ content, children }: { content: ReactNode; children: (describedBy: string) => ReactNode }) {
  const id = useId();
  return (
    <span className="tooltip">
      {children(id)}
      <span role="tooltip" id={id} className="tooltip__bubble">
        {content}
      </span>
    </span>
  );
}
