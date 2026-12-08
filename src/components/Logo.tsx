import { useId } from "react";

/**
 * App mark: a requirements list with a check (= verified requirements).
 * Same drawing as public/favicon.svg; ids are unique so several logos can share a page.
 */
export function Logo({ size = 32, className }: { size?: number; className?: string }) {
  const id = useId().replace(/:/g, "");
  return (
    <svg
      className={className}
      width={size}
      height={size}
      viewBox="0 0 32 32"
      role="img"
      aria-label="Requirement Verification Tool logo"
    >
      <defs>
        <linearGradient id={`${id}g`} x1="0" y1="0" x2="32" y2="32" gradientUnits="userSpaceOnUse">
          <stop offset="0" stopColor="#6366f1" />
          <stop offset="1" stopColor="#8b5cf6" />
        </linearGradient>
        <linearGradient id={`${id}s`} x1="0" y1="0" x2="0" y2="32" gradientUnits="userSpaceOnUse">
          <stop offset="0" stopColor="#fff" stopOpacity=".22" />
          <stop offset=".5" stopColor="#fff" stopOpacity="0" />
        </linearGradient>
      </defs>
      <rect width="32" height="32" rx="9" fill={`url(#${id}g)`} />
      <rect width="32" height="32" rx="9" fill={`url(#${id}s)`} />
      <g fill="none" stroke="#fff" strokeLinecap="round" strokeLinejoin="round">
        <path d="M9 9.5h14" strokeWidth="2.6" opacity=".95" />
        <path d="M9 15h8" strokeWidth="2.6" opacity=".7" />
        <path className="logo-check" d="M11.5 21.5l3.4 3.4 7.6-7.6" strokeWidth="3" />
      </g>
    </svg>
  );
}

export default Logo;
