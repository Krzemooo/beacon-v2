/** The "Show more" / "Show less" toggle under a clamped text; `controls` is the id of the text it opens. */
export function ShowMoreButton({
  open,
  controls,
  onToggle,
  label,
  openLabel,
}: {
  open: boolean;
  controls: string;
  onToggle: () => void;
  label: string;
  openLabel: string;
}) {
  return (
    <button
      type="button"
      className="btn-link btn-sm step-more"
      aria-expanded={open}
      aria-controls={controls}
      onClick={onToggle}
    >
      {open ? openLabel : label}
    </button>
  );
}
