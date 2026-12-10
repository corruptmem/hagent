/**
 * The hagent logo (TASK-231.7): a white house with two eyes on a violet
 * square. It has the same colours in both schemes. `public/favicon.svg` is
 * the same drawing for the browser tab: change the two together. The logo
 * is decoration, so its link needs a text label.
 */
export function Logo({ size = 32 }: { size?: number }) {
  return (
    <svg
      className="logo"
      width={size}
      height={size}
      viewBox="0 0 32 32"
      aria-hidden="true"
      focusable="false"
    >
      <rect width="32" height="32" rx="9" fill="#6363dd" />
      <path
        d="M16 7.5 24.5 14.3V22.5a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2V14.3Z"
        fill="#fff"
        stroke="#fff"
        strokeWidth="1.6"
        strokeLinejoin="round"
      />
      <rect x="11.4" y="15.4" width="2.8" height="5" rx="1.4" fill="#5252cc" />
      <rect x="17.8" y="15.4" width="2.8" height="5" rx="1.4" fill="#5252cc" />
    </svg>
  );
}
