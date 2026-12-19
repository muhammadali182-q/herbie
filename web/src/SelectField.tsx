import { useEffect, useRef, useState } from "react";

export type SelectOption = {
  value: string;
  label: string;
  disabled?: boolean;
};

type SelectFieldProps = {
  ariaLabel: string;
  value: string;
  options: SelectOption[];
  placeholder?: string;
  onChange: (value: string) => void;
};

export function SelectField({
  ariaLabel,
  value,
  options,
  placeholder = "Select an option",
  onChange,
}: SelectFieldProps) {
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  const selected = options.find((opt) => opt.value === value);

  useEffect(() => {
    if (!open) return;
    function onKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") setOpen(false);
    }
    function onMouseDown(event: MouseEvent) {
      if (rootRef.current && !rootRef.current.contains(event.target as Node)) {
        setOpen(false);
      }
    }
    document.addEventListener("keydown", onKeyDown);
    document.addEventListener("mousedown", onMouseDown);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      document.removeEventListener("mousedown", onMouseDown);
    };
  }, [open]);

  return (
    <div className="custom-select" ref={rootRef}>
      <button
        aria-expanded={open}
        aria-haspopup="listbox"
        aria-label={ariaLabel}
        className={open ? "select-trigger open" : "select-trigger"}
        onClick={() => setOpen((prev) => !prev)}
        type="button"
      >
        <span className={selected ? "select-value" : "select-placeholder"}>
          {selected ? selected.label : placeholder}
        </span>
        <svg
          aria-hidden="true"
          className="select-chevron"
          fill="none"
          height="14"
          stroke="currentColor"
          strokeLinecap="round"
          strokeLinejoin="round"
          strokeWidth="2"
          viewBox="0 0 24 24"
          width="14"
        >
          <path d="m6 9 6 6 6-6" />
        </svg>
      </button>
      {open ? (
        <div aria-label={ariaLabel} className="select-menu" role="listbox">
          {options.length ? options.map((opt) => (
            <button
              aria-selected={opt.value === value}
              className={opt.value === value ? "select-option selected" : "select-option"}
              disabled={opt.disabled}
              key={opt.value}
              onClick={() => {
                onChange(opt.value);
                setOpen(false);
              }}
              role="option"
              type="button"
            >
              <span>{opt.label}</span>
              {opt.value === value ? <span aria-hidden="true" className="select-check">&#10003;</span> : null}
            </button>
          )) : <p className="select-empty">{placeholder}</p>}
        </div>
      ) : null}
    </div>
  );
}
