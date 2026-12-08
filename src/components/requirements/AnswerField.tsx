export interface AnswerFieldProps {
  /** Unique DOM id for the text input; the error and checkbox ids derive from it. */
  id: string;
  question: string;
  value: string;
  onChange: (value: string) => void;
  /** An answer already stored for this question, shown above the input. */
  previous?: string | null;
  placeholder?: string;
  disabled?: boolean;
  /** Inline error shown under the field. */
  error?: string | null;
  /** When given, shows the "Accept as open (the freelancer decides)" checkbox. */
  acceptOpen?: { checked: boolean; onChange: (checked: boolean) => void };
}

/** A clarifying question with a text answer and, for the client, an "accept as open" option. */
export function AnswerField({
  id,
  question,
  value,
  onChange,
  previous,
  placeholder,
  disabled,
  error,
  acceptOpen,
}: AnswerFieldProps) {
  const errorId = `${id}-error`;
  return (
    <div className={error ? "answer-field answer-field--error" : "answer-field"}>
      <label className="answer-field__question" htmlFor={id}>
        {question}
      </label>
      {previous && <p className="answer-field__previous">Answered: {previous}</p>}
      <input
        id={id}
        className="select-input"
        type="text"
        value={value}
        placeholder={placeholder}
        disabled={disabled}
        aria-invalid={error ? true : undefined}
        aria-describedby={error ? errorId : undefined}
        onChange={(e) => onChange(e.target.value)}
      />
      {acceptOpen && (
        <label className="checkbox-label">
          <input
            type="checkbox"
            checked={acceptOpen.checked}
            disabled={disabled}
            onChange={(e) => acceptOpen.onChange(e.target.checked)}
          />
          Accept as open (the freelancer decides)
        </label>
      )}
      {error && (
        <p className="field-error" id={errorId}>
          {error}
        </p>
      )}
    </div>
  );
}

export default AnswerField;
