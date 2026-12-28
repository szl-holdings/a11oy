// SPDX-License-Identifier: Apache-2.0
// Prepare an inquiry locally. Only the visitor can open a mail app or send a message.
(() => {
  "use strict";
  const root = document.getElementById("pilot-request");
  const form = root.querySelector("form");
  const plan = form.elements.namedItem("subject");
  const subjects = new Map(Array.from(plan.querySelectorAll("[data-tier]"),
    option => [option.dataset.tier, option.value]));
  const preview = document.getElementById("inquiry-preview");
  const draft = document.getElementById("inquiry-draft");
  const status = document.getElementById("inquiry-status");
  const mail = document.getElementById("inquiry-mail");
  const address = document.getElementById("inquiry-address").textContent.trim();

  function clearDraft() {
    preview.hidden = true;
    mail.hidden = true;
    mail.removeAttribute("href");
    draft.value = "";
    status.textContent = "";
  }

  for (const event of ["input", "change", "reset"]) form.addEventListener(event, clearDraft);
  for (const event of ["pageshow", "pagehide", "popstate"]) window.addEventListener(event, clearDraft);

  for (const link of document.querySelectorAll('a[href="#pilot-request"][data-plan]')) {
    link.addEventListener("click", event => {
      if (event.button || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      clearDraft();
      plan.value = subjects.get(link.dataset.plan) || "";
      root.scrollIntoView();
      plan.focus({preventScroll: true});
    });
  }

  form.addEventListener("submit", event => {
    event.preventDefault();
    clearDraft();
    const subject = subjects.get(plan.selectedOptions[0]?.dataset.tier);
    if (!subject || !form.reportValidity()) return;
    const field = name => form.elements.namedItem(name).value.trim();
    const organization = field("organization");
    const body = [
      "Name: " + field("name"),
      "Work email: " + field("email"),
      ...(organization ? ["Organization: " + organization] : []),
      "",
      field("workflow"),
    ].join("\n").trimEnd();
    draft.value = "To: " + address + "\nSubject: " + subject + "\n\n" + body;

    // Keep the complete manual draft even when an app might truncate a long URL.
    const message = new URLSearchParams({subject, body: body.replace(/\n/g, "\r\n")});
    const href = "mailto:" + address + "?" + message.toString().replace(/\+/g, "%20");
    if (href.length <= 1800) {
      mail.href = href;
      mail.hidden = false;
      status.textContent = "Draft ready. Open your email app or copy the draft into webmail.";
    } else {
      status.textContent = "This draft is long. Copy it into your email app to keep the full message.";
    }
    preview.hidden = false;
    draft.focus();
  });

  document.getElementById("inquiry-select").addEventListener("click", () => {
    draft.focus();
    draft.select();
    status.textContent = "Draft selected. Use your device’s Copy command, then paste into email.";
  });
  document.getElementById("inquiry-direct").hidden = true;
  form.hidden = false;
})();
