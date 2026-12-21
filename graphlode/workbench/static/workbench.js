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
        var userInput = form.querySelector("input[name='username']");
        var passInput = form.querySelector("input[name='password']");
        var tokenInput = form.querySelector("input[name='token']");
        var nextPath = form.getAttribute("data-next-path") || "/workbench";
        var uname = userInput ? userInput.value.trim() : "";
        var pw = passInput ? passInput.value : "";
        var tok = tokenInput ? tokenInput.value : "";
        var loginPayload = uname && pw ? { username: uname, password: pw } : { token: tok };
        await apiRequest("POST", "/rpc/v1/workbench/session", loginPayload);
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
        var tCadSel = form.querySelector("[name='prepaid_reset_cadence']");
        var tMrrInp = form.querySelector("[name='monthly_mrr']");
        var tEhrInp = form.querySelector("[name='target_ehr_floor']");
        var tB1Chk = form.querySelector("[name='b1_value_covered_delivery']");
        var tB1RateInp = form.querySelector("[name='b1_covered_salaried_rate']");
        var tRcEl = form.querySelector("[name='rate_card_json']");
        var tSchedEl = form.querySelector("[name='rate_schedule_json']");
        var tRouteEl = form.querySelector("[name='realization_routing_json']");
        var tAgrId = tAgrSel ? tAgrSel.value : "";
        var tPayload = {};
        if (tArchSel && tArchSel.value.trim()) {
          tPayload.archetype = tArchSel.value.trim();
        }
        if (tCapInp && tCapInp.value.trim()) {
          tPayload.prepaid_hours_cap = tCapInp.value.trim();
        }
        if (tCadSel && tCadSel.value.trim()) {
          tPayload.prepaid_reset_cadence = tCadSel.value.trim();
        }
        if (tMrrInp && tMrrInp.value.trim()) {
          tPayload.monthly_mrr = tMrrInp.value.trim();
        }
        if (tEhrInp && tEhrInp.value.trim()) {
          tPayload.target_ehr_floor = tEhrInp.value.trim();
        }
        if (tB1Chk) {
          tPayload.b1_value_covered_delivery = Boolean(tB1Chk.checked);
        }
        if (tB1RateInp) {
          if (tB1RateInp.value.trim()) {
            tPayload.b1_covered_salaried_rate = tB1RateInp.value.trim();
          } else {
            tPayload.clear_b1_covered_salaried_rate = true;
          }
        }
        if (tRcEl && tRcEl.value.trim()) {
          tPayload.rate_card_matrix = JSON.parse(tRcEl.value);
        }
        if (tSchedEl && tSchedEl.value.trim()) {
          tPayload.rate_schedule = JSON.parse(tSchedEl.value);
        }
        if (tRouteEl && tRouteEl.value.trim()) {
          tPayload.realization_routing = JSON.parse(tRouteEl.value);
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

      if (action === "sop-predicate-form") {
        var sopJsonEl = form.querySelector("[name='sop_predicate_json']");
        var parsedSop = JSON.parse(sopJsonEl ? sopJsonEl.value : "{}");
        await apiRequest(
          "POST",
          "/rpc/v1/workbench/tenants/" + encodeURIComponent(tid) + "/sop_predicates",
          parsedSop
        );
        window.location.reload();
        return;
      }

      if (action === "brain-skill-upsert-form") {
        var skIdEl = form.querySelector("[name='skill_id']");
        var skTitleEl = form.querySelector("[name='skill_title']");
        var skTierEl = form.querySelector("[name='autonomy_tier']");
        var skLoraEl = form.querySelector("[name='lora_adapter_id']");
        var skSumEl = form.querySelector("[name='domain_summary']");
        var skExtEl = form.querySelector("[name='is_external_safe']");
        var skSopEl = form.querySelector("[name='operating_sop']");
        var skPlayEl = form.querySelector("[name='context_tool_playbook']");
        var skPitEl = form.querySelector("[name='common_pitfalls']");
        var skValEl = form.querySelector("[name='validator_checklist']");
        var skNoteEl = form.querySelector("[name='note']");
        var rawLora = skLoraEl ? skLoraEl.value.trim() : "";
        await apiRequest(
          "POST",
          "/rpc/v1/workbench/tenants/" + encodeURIComponent(tid) + "/brain/skills/upsert",
          {
            skill: {
              skill_id: skIdEl ? skIdEl.value.trim() : "",
              skill_title: skTitleEl ? skTitleEl.value.trim() : "",
              domain_summary: skSumEl ? skSumEl.value.trim() : "",
              autonomy_tier: skTierEl ? skTierEl.value : "ASSISTED_APPROVAL",
              lora_adapter_id: rawLora || null,
              is_external_safe: Boolean(skExtEl && skExtEl.checked),
              operating_sop: skSopEl ? skSopEl.value : "",
              context_tool_playbook: skPlayEl ? skPlayEl.value : "",
              common_pitfalls: skPitEl ? skPitEl.value : "",
              validator_checklist: skValEl ? skValEl.value : "",
              source_kind: "OPERATOR_AUTHORED"
            },
            note: skNoteEl ? skNoteEl.value.trim() : ""
          }
        );
        window.location.reload();
        return;
      }

      if (action === "brain-correction-form") {
        var cSrcEpEl = form.querySelector("[name='source_episode_id']");
        var cSkillEl = form.querySelector("[name='skill_id']");
        var cFhEl = form.querySelector("[name='was_false_hold']");
        var cQueryEl = form.querySelector("[name='query']");
        var cRespEl = form.querySelector("[name='corrected_response']");
        var cPayEl = form.querySelector("[name='corrected_payload_json']");
        var cNoteEl = form.querySelector("[name='note']");
        var parsedCorrPayload = JSON.parse(
          (cPayEl && cPayEl.value.trim()) ? cPayEl.value : "{}"
        );
        var corrReq = {
          query: cQueryEl ? cQueryEl.value.trim() : "",
          corrected_response: cRespEl ? cRespEl.value : "",
          corrected_payload: parsedCorrPayload,
          was_false_hold: Boolean(cFhEl && cFhEl.checked),
          note: cNoteEl ? cNoteEl.value.trim() : ""
        };
        if (cSrcEpEl && cSrcEpEl.value.trim()) {
          corrReq.source_episode_id = cSrcEpEl.value.trim();
        }
        if (cSkillEl && cSkillEl.value.trim()) {
          corrReq.skill_id = cSkillEl.value.trim();
        }
        await apiRequest(
          "POST",
          "/rpc/v1/workbench/tenants/" + encodeURIComponent(tid) + "/brain/corrections",
          corrReq
        );
        setStatus("Verified human correction sealed to audit_trail & TrajectorySink.", false);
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
    var cadEl = form.querySelector("[name='prepaid_reset_cadence']");
    var mrrEl = form.querySelector("[name='monthly_mrr']");
    var ehrEl = form.querySelector("[name='target_ehr_floor']");
    var b1El = form.querySelector("[name='b1_value_covered_delivery']");
    var b1RateEl = form.querySelector("[name='b1_covered_salaried_rate']");
    var rcEl = form.querySelector("[name='rate_card_json']");
    var schedEl = form.querySelector("[name='rate_schedule_json']");
    var routeEl = form.querySelector("[name='realization_routing_json']");
    if (archEl && opt.getAttribute("data-archetype")) {
      archEl.value = opt.getAttribute("data-archetype");
    }
    if (capEl && opt.getAttribute("data-prepaid-cap") !== null) {
      capEl.value = opt.getAttribute("data-prepaid-cap");
    }
    if (cadEl && opt.getAttribute("data-prepaid-cadence")) {
      cadEl.value = opt.getAttribute("data-prepaid-cadence");
    }
    if (mrrEl && opt.getAttribute("data-mrr") !== null) {
      mrrEl.value = opt.getAttribute("data-mrr");
    }
    if (ehrEl && opt.getAttribute("data-ehr-floor") !== null) {
      ehrEl.value = opt.getAttribute("data-ehr-floor");
    }
    if (b1El && opt.getAttribute("data-b1-covered") !== null) {
      b1El.checked = opt.getAttribute("data-b1-covered") === "true";
    }
    if (b1RateEl && opt.getAttribute("data-b1-salaried-rate") !== null) {
      b1RateEl.value = opt.getAttribute("data-b1-salaried-rate");
    }
    if (rcEl && opt.getAttribute("data-rate-card")) {
      try {
        rcEl.value = JSON.stringify(JSON.parse(opt.getAttribute("data-rate-card")), null, 2);
      } catch (_e) {
        rcEl.value = opt.getAttribute("data-rate-card");
      }
    }
    if (schedEl && opt.getAttribute("data-rate-schedule")) {
      try {
        schedEl.value = JSON.stringify(
          JSON.parse(opt.getAttribute("data-rate-schedule")),
          null,
          2
        );
      } catch (_e) {
        schedEl.value = opt.getAttribute("data-rate-schedule");
      }
    }
    if (routeEl && opt.getAttribute("data-realization-routing")) {
      try {
        routeEl.value = JSON.stringify(
          JSON.parse(opt.getAttribute("data-realization-routing")),
          null,
          2
        );
      } catch (_e) {
        routeEl.value = opt.getAttribute("data-realization-routing");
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

      if (action === "apply-sop-preset-btn") {
        ev.preventDefault();
        var presetForm = btn.closest("form[data-action='sop-preset-form']");
        var sopForm = document.querySelector("form[data-action='sop-predicate-form']");
        if (!presetForm || !sopForm) {
          return;
        }
        var kindSel = presetForm.querySelector("[name='preset_kind']");
        var codeInp = presetForm.querySelector("[name='sop_rule_code']");
        var paramInp = presetForm.querySelector("[name='preset_param']");
        var targetTa = sopForm.querySelector("[name='sop_predicate_json']");
        if (!targetTa) {
          return;
        }
        var kind = kindSel ? kindSel.value : "routine_scope";
        var code = (codeInp && codeInp.value.trim()) ? codeInp.value.trim() : "SOP-RULE-01";
        var pval = (paramInp && paramInp.value.trim()) ? paramInp.value.trim() : "";
        var zeroSha = "0000000000000000000000000000000000000000000000000000000000000000";
        var obj;
        if (kind === "maintenance_window") {
          var hrs = Number(pval || "24");
          obj = {
            sop_rule_code: code,
            source_doc_sha256: zeroSha,
            applies_to_buckets: ["VARIATION_DRAFT_OR_APPROVED"],
            condition_ast: {
              op: "within_maintenance_window_hours",
              hours: isNaN(hrs) || hrs <= 0 ? 24 : hrs,
              direction: "after"
            },
            effect: "FORBID_BUCKET",
            effect_params: {},
            remediation_hint: "Post-maintenance fallout within window must be absorbed under covered delivery."
          };
        } else if (kind === "vendor_fault") {
          obj = {
            sop_rule_code: code,
            source_doc_sha256: zeroSha,
            applies_to_buckets: ["VARIATION_DRAFT_OR_APPROVED", "COVERED_AYCE_DELIVERY"],
            condition_ast: {
              op: "field_eq",
              source: "custom_fields",
              key: "vendor_fault_confirmed",
              value: false
            },
            effect: "REQUIRE_BUCKET",
            effect_params: { required_bucket: "COVERED_AYCE_DELIVERY" },
            remediation_hint: "Unconfirmed vendor fault cannot be billed as variation; book COVERED_AYCE_DELIVERY."
          };
        } else if (kind === "cap_hours") {
          var cap = Number(pval || "4.0");
          obj = {
            sop_rule_code: code,
            source_doc_sha256: zeroSha,
            applies_to_buckets: ["VARIATION_DRAFT_OR_APPROVED"],
            condition_ast: {
              op: "field_eq",
              source: "work_event",
              key: "priority_level",
              value: "P2"
            },
            effect: "CAP_DEBIT_HOURS",
            effect_params: { max_debit_hours: isNaN(cap) || cap <= 0 ? 4.0 : cap },
            remediation_hint: "Debit hours exceed per-ticket SOP cap without written change approval."
          };
        } else {
          obj = {
            sop_rule_code: code,
            source_doc_sha256: zeroSha,
            applies_to_buckets: ["VARIATION_DRAFT_OR_APPROVED"],
            condition_ast: {
              op: "field_eq",
              source: "custom_fields",
              key: "work_scope",
              value: pval || "in_scope_routine"
            },
            effect: "FORBID_BUCKET",
            effect_params: {},
            remediation_hint: "Routine in-scope maintenance must book COVERED_AYCE_DELIVERY or abstain."
          };
        }
        targetTa.value = JSON.stringify(obj, null, 2);
        setStatus("Populated draft SOP predicate JSON from preset (" + kind + ").", false);
        return;
      }

      if (action === "approve-sop-predicate-btn" || action === "revoke-sop-predicate-btn") {
        ev.preventDefault();
        var predId = btn.getAttribute("data-predicate-id") || "";
        var sopActorEl = document.getElementById("wb-actor-input");
        var sopActor = (sopActorEl && sopActorEl.value) ? sopActorEl.value : "sdm";
        var suffix = action === "approve-sop-predicate-btn" ? "/approve" : "/revoke";
        var sopBody = action === "approve-sop-predicate-btn"
          ? { actor: sopActor, notes: "Approved in SDM Workbench" }
          : { actor: sopActor, reason: "Revoked in SDM Workbench" };
        var sopRes = await apiRequest(
          "POST",
          "/rpc/v1/workbench/tenants/" + encodeURIComponent(tid) +
            "/sop_predicates/" + encodeURIComponent(predId) + suffix,
          sopBody
        );
        if (sopRes && sopRes.impact_probe) {
          setStatus(
            "SOP armed. 50-ticket SAVEPOINT impact probe: " +
              String(sopRes.impact_probe.tickets_would_violate_count || 0) +
              " / " + String(sopRes.impact_probe.tickets_evaluated || 0) + " historical tickets affected.",
            false
          );
        }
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
        return;
      }

      if (action === "brain-mine-backtest-btn") {
        ev.preventDefault();
        setStatus("Running Two-Tier Company Brain Miner & SAVEPOINT historical backtest...", false);
        var mineRes = await apiRequest(
          "POST",
          "/rpc/v1/workbench/tenants/" + encodeURIComponent(tid) + "/brain/mine_and_backtest",
          { run_backtest: true }
        );
        setStatus(
          "Mined " + String(mineRes.rules_upserted || 0) + " rules, " +
            String(mineRes.processes_upserted || 0) + " processes, and seeded " +
            String(mineRes.skills_seeded || 0) + " skills (" +
            String(mineRes.records_backtested || 0) + " records backtested).",
          false
        );
        window.location.reload();
        return;
      }

      if (action === "brain-skill-decision-btn") {
        ev.preventDefault();
        var skillForm = btn.closest("form.brain-skill-form");
        if (!skillForm) {
          return;
        }
        var skillTid = skillForm.getAttribute("data-tenant-id") || "";
        var skillId = skillForm.getAttribute("data-skill-id") || "";
        var rawVer = parseInt(skillForm.getAttribute("data-skill-version") || "", 10);
        var curStatus = skillForm.getAttribute("data-skill-status") || "DRAFT";
        var skillDecision = btn.getAttribute("data-decision") || "DRAFT";
        var tierSel = skillForm.querySelector("select[name='autonomy_tier']");
        var loraInp = skillForm.querySelector("input[name='lora_adapter_id']");
        var skillNoteInp = skillForm.querySelector("input[name='note']");
        var skillDecisionPayload = {
          decision: skillDecision,
          note: skillNoteInp ? skillNoteInp.value.trim() : ""
        };
        if (!isNaN(rawVer) && rawVer >= 1) {
          skillDecisionPayload.version = rawVer;
        }
        if (curStatus === "DRAFT") {
          if (tierSel && tierSel.value) {
            skillDecisionPayload.autonomy_tier = tierSel.value;
          }
          if (loraInp) {
            skillDecisionPayload.lora_adapter_id = loraInp.value.trim();
          }
        }
        await apiRequest(
          "POST",
          "/rpc/v1/workbench/tenants/" + encodeURIComponent(skillTid) +
            "/brain/skills/" + encodeURIComponent(skillId) + "/decision",
          skillDecisionPayload
        );
        window.location.reload();
        return;
      }

      if (action === "brain-rule-decision-btn") {
        ev.preventDefault();
        var ruleForm = btn.closest("form.brain-rule-form");
        if (!ruleForm) {
          return;
        }
        var ruleTid = ruleForm.getAttribute("data-tenant-id") || "";
        var ruleId = ruleForm.getAttribute("data-rule-id") || "";
        var decision = btn.getAttribute("data-decision") || "DRAFT";
        var noteEl = ruleForm.querySelector("input[name='note']");
        var resRadio = ruleForm.querySelector("input[name='conflict_resolution']:checked");
        var customAstEl = ruleForm.querySelector("textarea[name='custom_ast_json']");
        var rulePayload = {
          decision: decision,
          note: noteEl ? noteEl.value.trim() : ""
        };
        if (decision === "CUSTOMER_APPROVED") {
          if (resRadio && resRadio.value) {
            rulePayload.conflict_resolution = resRadio.value;
          }
          var rawAst = customAstEl ? customAstEl.value.trim() : "";
          if (rulePayload.conflict_resolution === "CUSTOM_OVERRIDE" && !rawAst) {
            setStatus("CUSTOM_OVERRIDE requires a valid closed-AST JSON object in the textarea.", true);
            return;
          }
          if (rawAst) {
            var parsedAst;
            try {
              parsedAst = JSON.parse(rawAst);
            } catch (_parseErr) {
              setStatus("Custom Closed-AST JSON is invalid; please enter a valid JSON object.", true);
              return;
            }
            if (!parsedAst || typeof parsedAst !== "object" || Array.isArray(parsedAst)) {
              setStatus("Custom Closed-AST must be a JSON object (not an array or primitive).", true);
              return;
            }
            rulePayload.custom_ast_predicate = parsedAst;
          }
        }
        var ruleRes = await apiRequest(
          "POST",
          "/rpc/v1/workbench/tenants/" + encodeURIComponent(ruleTid) +
            "/brain/rules/" + encodeURIComponent(ruleId) + "/decision",
          rulePayload
        );
        if (decision === "CUSTOMER_APPROVED" && ruleRes && ruleRes.rule && ruleRes.rule.status === "DRAFT") {
          setStatus(
            "AST predicate updated; rule was auto-demoted to DRAFT for mandatory re-approval (GL010).",
            false
          );
        }
        window.location.reload();
        return;
      }

      if (action === "brain-process-decision-btn") {
        ev.preventDefault();
        var procForm = btn.closest("form.brain-process-form");
        if (!procForm) {
          return;
        }
        var procTid = procForm.getAttribute("data-tenant-id") || "";
        var procId = procForm.getAttribute("data-process-id") || "";
        var procDecision = btn.getAttribute("data-decision") || "DRAFT";
        var procNoteEl = procForm.querySelector("input[name='note']");
        var resolutions = {};
        if (procDecision === "CUSTOMER_APPROVED") {
          procForm.querySelectorAll("select.brain-contradiction-select").forEach(function (sel) {
            var key = sel.getAttribute("data-contradiction-key") || "";
            if (key && sel.value) {
              resolutions[key] = sel.value;
            }
          });
        }
        await apiRequest(
          "POST",
          "/rpc/v1/workbench/tenants/" + encodeURIComponent(procTid) +
            "/brain/processes/" + encodeURIComponent(procId) + "/decision",
          {
            decision: procDecision,
            contradiction_resolutions: resolutions,
            note: procNoteEl ? procNoteEl.value.trim() : ""
          }
        );
        window.location.reload();
        return;
      }

      if (action === "brain-doc-classify-btn") {
        ev.preventDefault();
        var evId = btn.getAttribute("data-evidence-id") || "";
        var isInternal = btn.getAttribute("data-is-internal") !== "false";
        await apiRequest(
          "POST",
          "/rpc/v1/workbench/tenants/" + encodeURIComponent(tid) + "/brain/docs/classification",
          {
            evidence_id: evId,
            is_internal_only: isInternal,
            note: "Confirmed in Screen D Workbench"
          }
        );
        window.location.reload();
      }
    } catch (err) {
      setStatus(err && err.message ? err.message : "Action failed", true);
    }
  });

  document.addEventListener("DOMContentLoaded", startCountdownTickers);
})();
