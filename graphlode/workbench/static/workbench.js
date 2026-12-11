/* Graphlode Air-Gapped SDM Workbench Controller — Zero External Dependencies, CSP 'self' */
(function () {
  "use strict";

  var MAX_UPLOAD_BYTES = 524288;

  function setStatus(message, isError) {
    var el = document.getElementById("wb-status");
    if (!el) {
      return;
    }
    el.textContent = message;
    el.className = isError ? "status-toast banner-danger" : "status-toast banner-warn";
  }

  async function apiRequest(method, path, bodyObj) {
    var opts = {
      method: method,
      credentials: "same-origin",
      headers: {
        "Accept": "application/json",
        "X-Graphlode-Request": "1"
      }
    };
    if (bodyObj !== undefined && bodyObj !== null) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(bodyObj);
    }
    var resp = await fetch(path, opts);
    var data = {};
    try {
      data = await resp.json();
    } catch (_err) {
      data = {};
    }
    if (!resp.ok) {
      var detail = data && data.detail ? String(data.detail) : ("HTTP " + resp.status);
      throw new Error(detail);
    }
    return data;
  }

  function readFileAsUtf8(fileInput) {
    return new Promise(function (resolve, reject) {
      if (!fileInput || !fileInput.files || fileInput.files.length === 0) {
        resolve("");
        return;
      }
      var file = fileInput.files[0];
      if (file.size > MAX_UPLOAD_BYTES) {
        reject(new Error("File exceeds 512 KiB limit"));
        return;
      }
      var reader = new FileReader();
      reader.onload = function () {
        resolve(String(reader.result || ""));
      };
      reader.onerror = function () {
        reject(new Error("Failed reading local file"));
      };
      reader.readAsText(file, "UTF-8");
    });
  }

  function startCountdownTickers() {
    var nodes = document.querySelectorAll("[data-countdown-seconds]");
    if (!nodes.length) {
      return;
    }
    window.setInterval(function () {
      nodes.forEach(function (node) {
        var raw = parseInt(node.getAttribute("data-countdown-seconds") || "", 10);
        if (isNaN(raw) || raw <= 0) {
          node.setAttribute("data-countdown-seconds", "0");
          node.textContent = "0s (ready for dispatch)";
          return;
        }
        var nextVal = raw - 1;
        node.setAttribute("data-countdown-seconds", String(nextVal));
        node.textContent = String(nextVal) + "s grace remaining";
      });
    }, 1000);
  }

  function collectSelectedTriageIds() {
    var boxes = document.querySelectorAll(".triage-select-box:checked");
    var ids = [];
    boxes.forEach(function (box) {
      var val = box.getAttribute("value");
      if (val) {
        ids.push(val);
      }
    });
    return ids;
  }

  document.addEventListener("submit", async function (ev) {
    var form = ev.target;
    if (!form || !form.getAttribute) {
      return;
    }
    var action = form.getAttribute("data-action");
    if (!action) {
      return;
    }
    ev.preventDefault();

    try {
      if (action === "login-form") {
        var tokenInput = form.querySelector("input[name='token']");
        var nextPath = form.getAttribute("data-next-path") || "/workbench";
        var tok = tokenInput ? tokenInput.value : "";
        await apiRequest("POST", "/rpc/v1/workbench/session", { token: tok });
        if (nextPath.indexOf("/workbench") !== 0) {
          nextPath = "/workbench";
        }
        window.location.assign(nextPath);
        return;
      }

      var tid = form.getAttribute("data-tenant-id") || "";

      if (action === "rider-upload-form") {
        var agrSel = form.querySelector("[name='agreement_id']");
        var slugInp = form.querySelector("[name='rider_slug']");
        var textInp = form.querySelector("[name='raw_text']");
        var fileInp = form.querySelector("input[type='file']");
        var overrideChk = form.querySelector("[name='override_matching_clause_codes']");
        var clearChk = form.querySelector("[name='clear_pdf_diagnostics']");
        var attInp = form.querySelector("[name='attachment_ref']");
        var fileText = await readFileAsUtf8(fileInp);
        var combinedText = fileText || (textInp ? textInp.value : "");
        var supBoxes = document.querySelectorAll(".supersede-clause-box:checked");
        var supUids = [];
        supBoxes.forEach(function (b) {
          if (b.value) {
            supUids.push(b.value);
          }
        });
        await apiRequest("POST", "/rpc/v1/workbench/tenants/" + encodeURIComponent(tid) + "/riders", {
          agreement_id: agrSel ? agrSel.value : "",
          rider_slug: slugInp ? slugInp.value : "rider_01",
          raw_text: combinedText,
          override_matching_clause_codes: Boolean(overrideChk && overrideChk.checked),
          supersede_clause_uids: supUids,
          clear_pdf_diagnostics: Boolean(!clearChk || clearChk.checked),
          attachment_ref: (attInp && attInp.value) ? attInp.value : null
        });
        window.location.reload();
        return;
      }

      if (action === "studio-mapping-form") {
        var rawJsonEl = form.querySelector("[name='mapping_json']");
        var parsedMapping = JSON.parse(rawJsonEl ? rawJsonEl.value : "{}");
        await apiRequest(
          "PUT",
          "/rpc/v1/workbench/tenants/" + encodeURIComponent(tid) + "/studio_mapping",
          parsedMapping
        );
        window.location.reload();
        return;
      }

      if (action === "runbook-upload-form") {
        var rbFileInp = form.querySelector("input[type='file']");
        var rbJsonEl = form.querySelector("[name='runbooks_json']");
        var rbText = (await readFileAsUtf8(rbFileInp)) || (rbJsonEl ? rbJsonEl.value : "[]");
        var parsedRunbooks = JSON.parse(rbText);
        await apiRequest(
          "POST",
          "/rpc/v1/workbench/tenants/" + encodeURIComponent(tid) + "/runbooks",
          parsedRunbooks
        );
        window.location.reload();
        return;
      }

      if (action === "agreement-terms-form") {
        var tAgrSel = form.querySelector("[name='agreement_id']");
        var tArchSel = form.querySelector("[name='archetype']");
        var tCapInp = form.querySelector("[name='prepaid_hours_cap']");
        var tMrrInp = form.querySelector("[name='monthly_mrr']");
        var tEhrInp = form.querySelector("[name='target_ehr_floor']");
        var tRcEl = form.querySelector("[name='rate_card_json']");
        var tAgrId = tAgrSel ? tAgrSel.value : "";
        var tPayload = {};
        if (tArchSel && tArchSel.value.trim()) {
          tPayload.archetype = tArchSel.value.trim();
        }
        if (tCapInp && tCapInp.value.trim()) {
          tPayload.prepaid_hours_cap = tCapInp.value.trim();
        }
        if (tMrrInp && tMrrInp.value.trim()) {
          tPayload.monthly_mrr = tMrrInp.value.trim();
        }
        if (tEhrInp && tEhrInp.value.trim()) {
          tPayload.target_ehr_floor = tEhrInp.value.trim();
        }
        if (tRcEl && tRcEl.value.trim()) {
          tPayload.rate_card_matrix = JSON.parse(tRcEl.value);
        }
        await apiRequest(
          "PUT",
          "/rpc/v1/workbench/tenants/" + encodeURIComponent(tid) +
            "/agreements/" + encodeURIComponent(tAgrId) + "/terms",
          tPayload
        );
        window.location.reload();
        return;
      }
    } catch (err) {
      setStatus(err && err.message ? err.message : "Operation failed", true);
    }
  });

  document.addEventListener("change", function (ev) {
    var sel = ev.target;
    if (!sel || sel.tagName !== "SELECT" || sel.name !== "agreement_id") {
      return;
    }
    var form = sel.closest && sel.closest("form[data-action='agreement-terms-form']");
    if (!form) {
      return;
    }
    var opt = sel.options[sel.selectedIndex];
    if (!opt) {
      return;
    }
    var archEl = form.querySelector("[name='archetype']");
    var capEl = form.querySelector("[name='prepaid_hours_cap']");
    var mrrEl = form.querySelector("[name='monthly_mrr']");
    var ehrEl = form.querySelector("[name='target_ehr_floor']");
    var rcEl = form.querySelector("[name='rate_card_json']");
    if (archEl && opt.getAttribute("data-archetype")) {
      archEl.value = opt.getAttribute("data-archetype");
    }
    if (capEl && opt.getAttribute("data-prepaid-cap") !== null) {
      capEl.value = opt.getAttribute("data-prepaid-cap");
    }
    if (mrrEl && opt.getAttribute("data-mrr") !== null) {
      mrrEl.value = opt.getAttribute("data-mrr");
    }
    if (ehrEl && opt.getAttribute("data-ehr-floor") !== null) {
      ehrEl.value = opt.getAttribute("data-ehr-floor");
    }
    if (rcEl && opt.getAttribute("data-rate-card")) {
      try {
        rcEl.value = JSON.stringify(JSON.parse(opt.getAttribute("data-rate-card")), null, 2);
      } catch (_e) {
        rcEl.value = opt.getAttribute("data-rate-card");
      }
    }
  });

  document.addEventListener("click", async function (ev) {
    var target = ev.target;
    if (!target || !target.closest) {
      return;
    }
    var btn = target.closest("[data-action]");
    if (!btn || btn.tagName === "FORM") {
      return;
    }
    var action = btn.getAttribute("data-action");
    var tid = btn.getAttribute("data-tenant-id") || "";

    try {
      if (action === "logout-btn") {
        ev.preventDefault();
        await apiRequest("POST", "/rpc/v1/workbench/session/logout", null);
        window.location.assign("/workbench");
        return;
      }

      if (action === "select-all-triage") {
        var checked = Boolean(btn.checked);
        document.querySelectorAll(".triage-select-box").forEach(function (box) {
          box.checked = checked;
        });
        return;
      }

      if (action === "dismiss-diagnostics-btn") {
        ev.preventDefault();
        await apiRequest(
          "POST",
          "/rpc/v1/workbench/tenants/" + encodeURIComponent(tid) + "/diagnostics/dismiss",
          { codes: null, attachment_ref: null }
        );
        window.location.reload();
        return;
      }

      if (action === "sign-off-agreement-btn") {
        ev.preventDefault();
        var agrId = btn.getAttribute("data-agreement-id") || "";
        var actorEl = document.getElementById("wb-actor-input");
        var actor = (actorEl && actorEl.value) ? actorEl.value : "sdm";
        await apiRequest(
          "POST",
          "/rpc/v1/workbench/tenants/" + encodeURIComponent(tid) +
            "/agreements/" + encodeURIComponent(agrId) + "/sign_off",
          { actor: actor, notes: "Signed off in SDM Workbench" }
        );
        window.location.reload();
        return;
      }

      if (action === "batch-approve-btn" || action === "batch-reject-btn") {
        ev.preventDefault();
        var ids = collectSelectedTriageIds();
        if (!ids.length) {
          setStatus("Select at least one triage item first.", true);
          return;
        }
        var batchActorEl = document.getElementById("wb-actor-input");
        var batchActor = (batchActorEl && batchActorEl.value) ? batchActorEl.value : "sdm";
        await apiRequest(
          "POST",
          "/rpc/v1/workbench/tenants/" + encodeURIComponent(tid) + "/triage/batch_resolve",
          {
            triage_ids: ids,
            action: action === "batch-approve-btn" ? "APPROVE" : "REJECT",
            actor: batchActor,
            notes: ""
          }
        );
        window.location.reload();
        return;
      }

      if (action === "single-approve-btn" || action === "single-reject-btn") {
        ev.preventDefault();
        var oneId = btn.getAttribute("data-triage-id") || "";
        var oneActorEl = document.getElementById("wb-actor-input");
        var oneActor = (oneActorEl && oneActorEl.value) ? oneActorEl.value : "sdm";
        await apiRequest(
          "POST",
          "/rpc/v1/workbench/tenants/" + encodeURIComponent(tid) + "/triage/batch_resolve",
          {
            triage_ids: [oneId],
            action: action === "single-approve-btn" ? "APPROVE" : "REJECT",
            actor: oneActor,
            notes: ""
          }
        );
        window.location.reload();
        return;
      }

      if (action === "run-discovery-btn") {
        ev.preventDefault();
        setStatus("Running ProcessDiscoveryMiner (50-ticket SAVEPOINT probe)...", false);
        var res = await apiRequest(
          "POST",
          "/rpc/v1/workbench/tenants/" + encodeURIComponent(tid) + "/discovery/mine",
          { min_cluster_support: 2, max_proposals: 10, sample_size: 50 }
        );
        setStatus("Staged " + String(res.staged_count || 0) + " proposals.", false);
        window.location.reload();
        return;
      }

      if (action === "undo-rule-btn") {
        ev.preventDefault();
        var slug = btn.getAttribute("data-rule-slug") || "";
        var uid = btn.getAttribute("data-rule-uid") || null;
        var undoActorEl = document.getElementById("wb-actor-input");
        var undoActor = (undoActorEl && undoActorEl.value) ? undoActorEl.value : "sdm";
        await apiRequest(
          "POST",
          "/rpc/v1/workbench/tenants/" + encodeURIComponent(tid) +
            "/rules/" + encodeURIComponent(slug) + "/undo",
          {
            actor: undoActor,
            reason: "sdm_workbench_60s_undo",
            rule_entity_uid: uid
          }
        );
        window.location.reload();
        return;
      }

      if (action === "drain-outbox-btn") {
        ev.preventDefault();
        await apiRequest(
          "POST",
          "/rpc/v1/workbench/tenants/" + encodeURIComponent(tid) + "/outbox/drain?limit=25",
          null
        );
        window.location.reload();
      }
    } catch (err) {
      setStatus(err && err.message ? err.message : "Action failed", true);
    }
  });

  document.addEventListener("DOMContentLoaded", startCountdownTickers);
})();
