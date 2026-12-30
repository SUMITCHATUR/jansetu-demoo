const FACTORS = [
  {
    key: 'reported_severity',
    label: 'prioritySeverityLabel',
    options: [
      'prioritySeverity1',
      'prioritySeverity2',
      'prioritySeverity3',
      'prioritySeverity4',
    ],
  },
  {
    key: 'reported_urgency',
    label: 'priorityUrgencyLabel',
    options: [
      'priorityUrgency1',
      'priorityUrgency2',
      'priorityUrgency3',
      'priorityUrgency4',
    ],
  },
  {
    key: 'reported_affected_population',
    label: 'priorityPopulationLabel',
    options: [
      'priorityPopulation1',
      'priorityPopulation2',
      'priorityPopulation3',
      'priorityPopulation4',
    ],
  },
]

export function PriorityImpactFields({
  t,
  values,
  onChange,
  idPrefix,
  disabled = false,
}) {
  return (
    <fieldset className="priority-impact-fields" disabled={disabled}>
      <legend>{t.priorityContextTitle}</legend>
      <p>{t.priorityContextNotice}</p>
      <div className="priority-impact-grid">
        {FACTORS.map((factor) => {
          const id = `${idPrefix}-${factor.key}`
          return (
            <div className="priority-impact-field" key={factor.key}>
              <label htmlFor={id}>{t[factor.label]}</label>
              <select
                id={id}
                value={values[factor.key] ?? ''}
                onChange={(event) =>
                  onChange(
                    factor.key,
                    event.target.value ? Number(event.target.value) : null
                  )
                }
              >
                <option value="">{t.priorityUnknown}</option>
                {factor.options.map((option, index) => (
                  <option value={index + 1} key={option}>
                    {t[option]}
                  </option>
                ))}
              </select>
            </div>
          )
        })}
      </div>
    </fieldset>
  )
}
