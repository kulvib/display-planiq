// Keep exact input text until the server confirms the edited field.
export function editConfigurationDraft(draft, baseline, field, value) {
  const next = { ...draft };
  if (value === baseline[field]) delete next[field];
  else next[field] = value;
  return next;
}

export function reconcileConfigurationDraft(draft, baseline) {
  const matching = Object.keys(draft).filter((field) => draft[field] === baseline[field]);
  if (!matching.length) return draft;
  const next = { ...draft };
  matching.forEach((field) => delete next[field]);
  return next;
}
