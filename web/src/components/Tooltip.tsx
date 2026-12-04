import { useId, type ReactNode } from "react";

/**
 * Shows `content` on hover and on keyboard focus. The trigger must be
 * focusable; the bubble is linked with aria-describedby so screen readers read
 * it too.
 */
export function Tooltip({
  content,
  children,
  align = "center",
}: {
  content: ReactNode;
  children: (describedBy: string) => ReactNode;
  /** Which edge of the trigger the bubble lines up with. */
  align?: "center" | "start" | "end";
}) {
  const id = useId();
  return (
    <span className={align === "center" ? "tooltip" : `tooltip tooltip--${align}`}>
      {children(id)}
      <span role="tooltip" id={id} className="tooltip__bubble">
        {content}
      </span>
    </span>
  );
}
