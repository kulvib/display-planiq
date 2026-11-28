// Reserve a real browsing context during the confirmation gesture. Opening
// a new tab after awaiting reauthentication can be blocked by Safari/Chrome.
// Submit the same-origin native POST only after a valid grant; never buffer
// the ZIP, put the grant in a URL, or persist the grant in browser storage.
export function reserveBackupDownload(browser = window, doc = document) {
  const target = "planiq-backup-" + browser.crypto.randomUUID();
  const popup = browser.open("about:blank", target);
  if (!popup || popup.closed) {
    throw new Error("Browseren blokerer downloadvinduet. Tillad pop op-vinduer for PlanIQ og prøv igen.");
  }
  let submitted = false;
  let cancelled = false;
  function cancel() {
    cancelled = true;
    if (!submitted && !popup.closed) popup.close();
  }
  function submit(grant) {
    if (cancelled || submitted || popup.closed) {
      throw new Error("Downloadvinduet blev lukket. Opret en ny backup.");
    }
    if (!/^[A-Za-z0-9_-]{43}$/.test(grant?.ticket) || grant.expires_in !== 90) {
      throw new Error("Ukendt downloadtilladelse");
    }
    const form = doc.createElement("form");
    form.method = "post";
    form.action = "/api/superadmin/backup/download";
    form.target = target;
    form.hidden = true;
    const input = doc.createElement("input");
    input.type = "hidden";
    input.name = "ticket";
    input.value = grant.ticket;
    form.append(input);
    doc.body.append(form);
    try {
      form.submit();
      submitted = true;
    } finally {
      // Keep the form connected through the native submission task. Remove
      // the temporary capability and form afterwards, including on failure.
      browser.setTimeout(() => { input.value = ""; form.remove(); }, 0);
    }
  }
  return { submit, cancel };
}
