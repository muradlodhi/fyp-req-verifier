export interface CountChipOption<K extends string> {
  key: K;
  label: string;
  count: number;
}

export interface CountChipsProps<K extends string> {
  options: readonly CountChipOption<K>[];
  selected: K;
  onSelect: (key: K) => void;
  ariaLabel: string;
}

/** A row of toggle chips such as "All (56) | Needs attention (13)". */
export function CountChips<K extends string>({ options, selected, onSelect, ariaLabel }: CountChipsProps<K>) {
  return (
    <div className="count-chips" role="group" aria-label={ariaLabel}>
      {options.map((o) => (
        <button
          key={o.key}
          type="button"
          className={o.key === selected ? "chip chip--active" : "chip"}
          aria-pressed={o.key === selected}
          onClick={() => onSelect(o.key)}
        >
          {o.label} ({o.count})
        </button>
      ))}
    </div>
  );
}

export default CountChips;
