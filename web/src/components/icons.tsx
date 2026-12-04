// Inline SVG icons. Decorative by default (aria-hidden); every use sits next to
// text or carries an accessible name through its parent.
import type { ReactNode } from "react";

function Svg({ children, className }: { children: ReactNode; className?: string | undefined }) {
  return (
    <svg
      className={className ?? "icon"}
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.6"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      {children}
    </svg>
  );
}

interface IconProps {
  className?: string;
}

export const IconUser = ({ className }: IconProps) => (
  <Svg className={className}>
    <circle cx="8" cy="5.5" r="2.5" />
    <path d="M3 13.5c.8-2.4 2.7-3.5 5-3.5s4.2 1.1 5 3.5" />
  </Svg>
);
export const IconCheck = ({ className }: IconProps) => (
  <Svg className={className}>
    <path d="M8 1.5 13.5 4v4c0 3.2-2.4 5.6-5.5 6.5C4.9 13.6 2.5 11.2 2.5 8V4z" />
    <path d="m5.5 8 1.8 1.8L10.8 6.3" />
  </Svg>
);
export const IconWarn = ({ className }: IconProps) => (
  <Svg className={className}>
    <path d="M8 2 14.5 13.5h-13z" />
    <path d="M8 6.5v3M8 11.5v.01" />
  </Svg>
);
export const IconLock = ({ className }: IconProps) => (
  <Svg className={className}>
    <rect x="3" y="7" width="10" height="7" rx="1.5" />
    <path d="M5.5 7V5a2.5 2.5 0 0 1 5 0v2" />
  </Svg>
);
export const IconGlobe = ({ className }: IconProps) => (
  <Svg className={className}>
    <circle cx="8" cy="8" r="6" />
    <path d="M2 8h12M8 2c1.8 1.7 2.6 3.7 2.6 6S9.8 12.3 8 14M8 2C6.2 3.7 5.4 5.7 5.4 8s.8 4.3 2.6 6" />
  </Svg>
);
export const IconBlock = ({ className }: IconProps) => (
  <Svg className={className}>
    <circle cx="8" cy="8" r="6" />
    <path d="m3.8 3.8 8.4 8.4" />
  </Svg>
);
export const IconChevron = ({ className }: IconProps) => (
  <Svg className={className}>
    <path d="m6 3.5 4.5 4.5L6 12.5" />
  </Svg>
);
export const IconAlert = ({ className }: IconProps) => (
  <Svg className={className}>
    <circle cx="8" cy="8" r="6" />
    <path d="M8 4.8v3.6M8 11v.01" />
  </Svg>
);
export const IconPlay = ({ className }: IconProps) => (
  <Svg className={className}>
    <path d="M5 3.5v9l7-4.5z" />
  </Svg>
);
export const IconPause = ({ className }: IconProps) => (
  <Svg className={className}>
    <path d="M5.5 3.5v9M10.5 3.5v9" />
  </Svg>
);
export const IconPrev = ({ className }: IconProps) => (
  <Svg className={className}>
    <path d="M4 3.5v9M12 3.5 6.5 8l5.5 4.5z" />
  </Svg>
);
export const IconNext = ({ className }: IconProps) => (
  <Svg className={className}>
    <path d="M12 3.5v9M4 3.5 9.5 8 4 12.5z" />
  </Svg>
);
export const IconShield = ({ className }: IconProps) => (
  <Svg className={className}>
    <path d="M8 1.5 13.5 4v4c0 3.2-2.4 5.6-5.5 6.5C4.9 13.6 2.5 11.2 2.5 8V4z" />
    <path d="M8 4.5v6.5" />
  </Svg>
);
export const IconInfo = ({ className }: IconProps) => (
  <Svg className={className}>
    <circle cx="8" cy="8" r="6" />
    <path d="M8 7.2v3.8M8 5v.01" />
  </Svg>
);
export const IconSend = ({ className }: IconProps) => (
  <Svg className={className}>
    <path d="M14 2 7 9M14 2l-4.5 12L7 9 2 6.5z" />
  </Svg>
);
