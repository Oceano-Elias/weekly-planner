import { useId, type ButtonHTMLAttributes, type ReactNode } from 'react';

export function Button({
  tone = 'quiet',
  className = '',
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement> & { tone?: 'primary' | 'quiet' | 'bare' }) {
  const tones = {
    primary: 'bg-ink text-pit font-semibold hover:bg-white',
    quiet: 'bg-raised text-ink hover:bg-hover',
    bare: 'text-dim hover:text-ink hover:bg-raised',
  };
  return (
    <button
      type="button"
      className={`inline-flex h-8 shrink-0 items-center justify-center gap-1.5 whitespace-nowrap rounded-md px-3 transition-colors disabled:pointer-events-none disabled:opacity-40 ${tones[tone]} ${className}`}
      {...props}
    />
  );
}

export function Slider(props: {
  label: string;
  value: number;
  min: number;
  max: number;
  step?: number;
  unit?: string;
  hint?: string;
  onChange: (value: number) => void;
}) {
  const { label, value, min, max, step = 1, unit = '', hint, onChange } = props;
  const id = useId();
  const fill = ((value - min) / (max - min)) * 100;
  return (
    <div title={hint}>
      <div className="flex items-baseline justify-between">
        <label htmlFor={id} className="text-dim">
          {label}
        </label>
        <output htmlFor={id} className="font-mono text-xs tabular-nums">
          {value}
          {unit}
        </output>
      </div>
      <input
        id={id}
        type="range"
        min={min}
        max={max}
        step={step}
        value={value}
        style={{ '--fill': `${fill}%` } as React.CSSProperties}
        onChange={(event) => onChange(Number(event.target.value))}
        // Arrow keys still work; releasing focus after a drag gives the canvas its shortcuts back.
        onPointerUp={(event) => event.currentTarget.blur()}
      />
    </div>
  );
}

export function Segmented<T extends string>(props: {
  label: string;
  value: T;
  options: { value: T; label: string; title?: string }[];
  onChange: (value: T) => void;
}) {
  return (
    <div role="radiogroup" aria-label={props.label} className="flex rounded-md bg-pit p-0.5">
      {props.options.map((option) => {
        const active = option.value === props.value;
        return (
          <button
            key={option.value}
            type="button"
            role="radio"
            aria-checked={active}
            title={option.title}
            onClick={() => props.onChange(option.value)}
            className={`h-7 flex-1 whitespace-nowrap rounded-[5px] px-2 transition-colors ${
              active ? 'bg-hover text-ink' : 'text-dim hover:text-ink'
            }`}
          >
            {option.label}
          </button>
        );
      })}
    </div>
  );
}

export function Checkbox(props: {
  label: string;
  hint?: string;
  checked: boolean;
  onChange: (checked: boolean) => void;
}) {
  return (
    <label className="flex items-start gap-2" title={props.hint}>
      <input
        type="checkbox"
        className="mt-0.5 size-3.5 accent-ink"
        checked={props.checked}
        onChange={(event) => props.onChange(event.target.checked)}
      />
      <span className="text-dim">{props.label}</span>
    </label>
  );
}

export function TextField(props: {
  label: string;
  value: string;
  placeholder?: string;
  rows?: number;
  onChange: (value: string) => void;
  onSubmit?: () => void;
}) {
  const id = useId();
  const shared = {
    id,
    value: props.value,
    placeholder: props.placeholder,
    className:
      'w-full rounded-md border border-line bg-pit px-2.5 py-1.5 text-ink placeholder:text-faint focus:border-faint focus:outline-none select-text',
  };
  return (
    <div>
      <label htmlFor={id} className="mb-1 block text-dim">
        {props.label}
      </label>
      {props.rows ? (
        <textarea {...shared} rows={props.rows} onChange={(event) => props.onChange(event.target.value)} />
      ) : (
        <input
          {...shared}
          onChange={(event) => props.onChange(event.target.value)}
          onKeyDown={(event) => event.key === 'Enter' && props.onSubmit?.()}
        />
      )}
    </div>
  );
}

export function Section({ title, aside, children }: { title: string; aside?: ReactNode; children: ReactNode }) {
  return (
    <section className="border-b border-line px-4 py-4">
      <div className="mb-3 flex h-5 items-center justify-between">
        <h2 className="font-semibold">{title}</h2>
        {aside}
      </div>
      <div className="flex flex-col gap-3">{children}</div>
    </section>
  );
}

export function Disclosure({ title, children }: { title: string; children: ReactNode }) {
  return (
    <details className="group">
      <summary className="list-none text-dim hover:text-ink [&::-webkit-details-marker]:hidden">
        <span className="mr-1.5 inline-block transition-transform group-open:rotate-90">›</span>
        {title}
      </summary>
      <div className="mt-3 flex flex-col gap-3">{children}</div>
    </details>
  );
}
