export function BrandMark({ className = "h-7 w-7" }: { className?: string }) {
  return (
    <svg
      viewBox="0 0 32 32"
      fill="none"
      aria-hidden="true"
      className={className}
    >
      <rect width="32" height="32" rx="8" fill="#4338CA" />
      <path
        d="M16 6.5L23.5 9.6V15.5C23.5 20.1 20.3 24.1 16 25.5C11.7 24.1 8.5 20.1 8.5 15.5V9.6L16 6.5Z"
        stroke="#FFFFFF"
        strokeWidth="1.8"
        strokeLinejoin="round"
      />
      <path
        d="M12.75 15.9L14.9 18.05L19.5 13.45"
        stroke="#6EE7B7"
        strokeWidth="2"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}
