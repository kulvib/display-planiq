/** Page-local dark workspace surfaces; not a global theme or authorization change. */
export const releaseColors = Object.freeze({
  panel: "#111c30",
  field: "#020617",
  panelBorder: "#64748b",
  fieldBorder: "#94a3b8",
  focus: "#7dd3fc",
  disabledBorder: "#475569",
});
export const releasePanelSx = {
  minWidth: 0, p: {xs:2,md:2.5}, borderRadius:2,
  bgcolor:releaseColors.panel, border:`1px solid ${releaseColors.panelBorder}`,
  backgroundImage:"none", boxShadow:"none",
};
export const releaseFieldSx = {
  "& .MuiOutlinedInput-root": {
    bgcolor:releaseColors.field,
    "& .MuiOutlinedInput-notchedOutline": {borderColor:releaseColors.fieldBorder},
    "&:hover:not(.Mui-disabled):not(.Mui-error) .MuiOutlinedInput-notchedOutline": {borderColor:releaseColors.focus},
    "&.Mui-focused:not(.Mui-error) .MuiOutlinedInput-notchedOutline": {borderColor:releaseColors.focus,borderWidth:2},
    "&.Mui-disabled .MuiOutlinedInput-notchedOutline": {borderColor:releaseColors.disabledBorder},
    "&.Mui-error .MuiOutlinedInput-notchedOutline": {borderColor:"error.main"},
  },
  "& .MuiButton-outlined:not(.Mui-disabled)": {borderColor:releaseColors.fieldBorder},
  "& .MuiAccordion-root": {border:`1px solid ${releaseColors.panelBorder}`,backgroundImage:"none",boxShadow:"none",minWidth:0},
  "& .MuiAlert-message": {minWidth:0,overflowWrap:"anywhere"},
};
export const releaseActionsSx = {
  display:"grid", gap:2, alignItems:"stretch",
  gridTemplateColumns:"repeat(auto-fit, minmax(min(100%, 440px), 1fr))",
  "& > *": {minWidth:0},
};
