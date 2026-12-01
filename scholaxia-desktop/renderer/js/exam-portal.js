/*
 * Scholaxia Examination Portal — desktop port of static/app/exam-app.html.
 * Same UI and same offline engine as the website (§13–§24):
 *   reg number + access code login → exam cards → download package →
 *   offline CBT runner → sealed submissions sync when back online.
 * Desktop adaptations only:
 *   - API base: desktop-server proxy (/api-proxy) on 127.0.0.1/localhost,
 *     same-origin on prod domains (mirrors js/api.js).
 *   - Session keys: sia_exam_token / sia_exam_user (desktop-wide exam session),
 *     with one-time migration from the website keys (sx_exam_token / sx_exam_user).
 */
(function () {
  var API;
  (function detectApi() {
    var host = "";
    try { host = String((window.location && window.location.hostname) || "").toLowerCase(); } catch (e) {}
    if (host === "127.0.0.1" || host === "localhost") {
      API = window.location.origin + "/api-proxy/api/v1";
      return;
    }
    if (/scholaxia1\.onrender\.com$/.test(host) || /\.scholaxia\.com$/.test(host)) {
      API = window.location.origin + "/api/v1";
      return;
    }
    API = "https://scholaxia1.onrender.com/api/v1";
  })();

  var TK = "sia_exam_token", TU = "sia_exam_user";
  // One-time migration from the website portal keys so a student who already
  // downloaded exams on this device keeps their packages + session.
  try {
    var legacyTok = localStorage.getItem("sx_exam_token");
    if (legacyTok && !localStorage.getItem(TK)) localStorage.setItem(TK, legacyTok);
    var legacyUser = localStorage.getItem("sx_exam_user");
    if (legacyUser && !localStorage.getItem(TU)) localStorage.setItem(TU, legacyUser);
  } catch (e) { /* ignore */ }

  var S = { token: localStorage.getItem(TK) || null, me: null, exams: [], current: null, loginTyped: null };

  /* ── PER-STUDENT DEVICE STATE ──
     Shared exam devices hand over between students after each submission.
     Paper, attempt, offline queue and sealed submission keys are namespaced by
     the student's registration number so the next student can never read the
     previous student's answers or have them synced under the wrong account. */
  function normOwner(reg) {
    return String(reg == null ? "" : reg).trim().toUpperCase().replace(/[^A-Z0-9]+/g, "_").replace(/^_+|_+$/g, "");
  }
  function currentOwner() {
    var m = S.me || {};
    var typed = S.loginTyped || {};
    return normOwner(m.reg_number || typed.reg || "");
  }
  function stateKeyFor(kind, owner, id) {
    return "sia2_" + kind + "__" + (owner || "anon") + "__" + id;
  }
  function stateKey(kind, id) { return stateKeyFor(kind, currentOwner(), id); }
  var $ = function (id) { return document.getElementById(id); };
  var esc = function (s) { return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]; }); };

    /* Maths symbols: a paper stores its maths as text ("x^{2}", "9^{1/4}",
     "9^((1)/(4))", "a_1"), so draw the power/subscript instead of leaving a
     flat digit beside the letter — otherwise x² reads as x2 and students get
     it wrong. Brackets are matched with their pair, because Word's equation
     editor writes a power of a fraction as 9^((1)/(4)) and a single regex
     stopped at the first bracket, printing "9^(1)/(4))". Everything is escaped
     first, so only the <sup>/<sub> we add are markup. */
  var mathHtml = function (s) {
    var text = esc(s), out = "", i = 0;
    while (i < text.length) {
      var ch = text.charAt(i);
      if ((ch === "^" || ch === "_") && i > 0 && /[A-Za-z0-9)\]]/.test(text.charAt(i - 1))) {
        var open = text.charAt(i + 1);
        var close = open === "{" ? "}" : open === "(" ? ")" : "";
        var inner = null, next = i;
        if (close) {
          var depth = 0, j = i + 1;
          for (; j < text.length; j++) {
            if (text.charAt(j) === open) depth++;
            else if (text.charAt(j) === close && !--depth) break;
          }
          if (j < text.length) { inner = text.slice(i + 2, j); next = j + 1; }
        } else {
          var word = /^[0-9A-Za-z+\-\u2212]{1,3}/.exec(text.slice(i + 1));
          if (word) { inner = word[0]; next = i + 1 + inner.length; }
        }
        if (inner !== null) {
          /* A power of a fraction: (1)/(4) reads better as 1/4 on the raise. */
          var frac = /^\(([^()]+)\)\/\(([^()]+)\)$/.exec(inner);
          if (frac) inner = frac[1] + "/" + frac[2];
          out += (ch === "^" ? "<sup>" : "<sub>") + inner + (ch === "^" ? "</sup>" : "</sub>");
          i = next;
          continue;
        }
      }
      out += ch;
      i++;
    }
    return out;
  };

  function toast(msg) { var t = $("toast"); t.textContent = msg; t.style.display = "block"; clearTimeout(t._h); t._h = setTimeout(function () { t.style.display = "none"; }, 3200); }
  function detailOf(d) {
    if (!d) return null;
    var det = d.detail != null ? d.detail : (d.message != null ? d.message : null);
    if (det == null) return null;
    if (typeof det === "string") return det;
    if (Array.isArray(det)) return det.map(function (v) { return v && v.msg ? v.msg : ""; }).filter(Boolean).join("; ") || "Invalid input";
    try { return det.msg || JSON.stringify(det); } catch (_) { return "Request failed"; }
  }
  function isOnline() { return navigator.onLine !== false; }
  function api(path, opts) {
    opts = opts || {};
    var h = {};
    if (!opts.form) h["Content-Type"] = "application/json";
    if (S.token) h["Authorization"] = "Bearer " + S.token;
    return fetch(API + path, { method: opts.method || "GET", headers: h, body: opts.body ? JSON.stringify(opts.body) : undefined })
      .then(function (r) {
        return r.text().then(function (txt) {
          var d = null; try { d = txt ? JSON.parse(txt) : null; } catch (_) {}
          if (r.status === 401 && path !== "/school-cbt/student/login") {
            logout();
            var ex401 = new Error(detailOf(d) || "Session expired — log in again."); ex401.status = 401; throw ex401;
          }
          if (!r.ok) { var exHttp = new Error(detailOf(d) || ("Request failed (" + r.status + ")")); exHttp.status = r.status; throw exHttp; }
          return d;
        });
      });
  }

  /* ── TRUE OFFLINE STORE (§16–§23) — one per-student, per-exam key ──
     sia2_exam_pkg__<reg>__<id>    : downloaded exam package (server-verified order)
     sia2_attempt__<reg>__<examId> : { attemptId, exam, seconds, questions, answers, flags } — survives reload/offline
     sia2_offq__<reg>__<examId>    : answers saved on the device while offline
     sia2_pending__<reg>__<examId> : sealed FULL submission awaiting secure sync
     sia2_sealed__<reg>__<examId>  : marks a sealed submission as awaiting sync
  */
  var K = {
    pkg: function (id) { return stateKey("exam_pkg", id); },
    att: function (id) { return stateKey("attempt", id); },
    pend: function (id) { return stateKey("pending", id); },
    offq: function (id) { return stateKey("offq", id); },
    seal: function (id) { return stateKey("sealed", id); },
    retake: function (id) { return stateKey("retake_cleared", id); },
  };
  function lsGet(k) { try { var v = localStorage.getItem(k); return v ? JSON.parse(v) : null; } catch (e) { return null; } }
  function lsSet(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); return true; } catch (e) { return false; } }
  function lsDel(k) { try { localStorage.removeItem(k); } catch (e) {} }
  function allKeysWithPrefix(prefix) {
    var out = [];
    try {
      Object.keys(localStorage).forEach(function (k) { if (k.indexOf(prefix) === 0) out.push(k); });
    } catch (e) {}
    return out;
  }
  function listOwned(kind) {
    var prefix = "sia2_" + kind + "__" + (currentOwner() || "anon") + "__";
    return allKeysWithPrefix(prefix).map(function (k) {
      return { key: k, examId: k.slice(prefix.length) };
    });
  }
  function allPkgKeys() {
    return allKeysWithPrefix("sia2_exam_pkg__")
      .concat(allKeysWithPrefix("sia_exam_pkg_"))
      .concat(allKeysWithPrefix("sx_exam_pkg_"));
  }
  function examIdFromPkgKey(k) {
    if (k.indexOf("sia2_exam_pkg__") === 0) {
      var rest = k.slice("sia2_exam_pkg__".length);
      var cut = rest.indexOf("__");
      return cut >= 0 ? rest.slice(cut + 2) : rest;
    }
    return k.replace(/^sia_exam_pkg_|^sx_exam_pkg_/, "");
  }
  /* One-time migration of old exam-only keys (sia_* and the website's sx_*).
     Packages know their owner; attempt/queue/seal keys move with the package
     for that exam. Unknown owners are dropped rather than exposed to the next
     student on this device. */
  function migrateLegacyState() {
    var ownerByExam = {};
    function migratePkgs(prefix) {
      allKeysWithPrefix(prefix).forEach(function (k) {
        var examId = k.slice(prefix.length);
        var pkg = lsGet(k);
        var owner = normOwner(pkg && pkg.student && pkg.student.reg_number);
        if (!ownerByExam[examId]) ownerByExam[examId] = owner;
        if (owner) {
          var nk = stateKeyFor("exam_pkg", owner, examId);
          if (!lsGet(nk)) lsSet(nk, pkg);
        }
        lsDel(k);
      });
    }
    migratePkgs("sia_exam_pkg_");
    migratePkgs("sx_exam_pkg_");
    [
      ["sia_attempt_", "attempt"], ["sx_attempt_", "attempt"],
      ["sia_offq_", "offq"], ["sx_offq_", "offq"],
      ["sia_pending_", "pending"], ["sx_pending_", "pending"],
      ["sia_sealed_", "sealed"], ["sx_sealed_", "sealed"],
      ["sia_retake_cleared_", "retake_cleared"], ["sx_retake_cleared_", "retake_cleared"],
    ].forEach(function (pair) {
      allKeysWithPrefix(pair[0]).forEach(function (k) {
        var examId = k.slice(pair[0].length);
        var val = lsGet(k);
        // Never fall back to the current login: an unattributable key is
        // dropped so it cannot be replayed under the next student's account.
        var owner = ownerByExam[examId] || normOwner(val && (val.owner || val.reg_number));
        if (pair[1] === "pending" && val && !val.owner) val.owner = owner;
        if (owner) {
          var nk = stateKeyFor(pair[1], owner, examId);
          if (!lsGet(nk)) lsSet(nk, val);
        }
        lsDel(k);
      });
    });
  }

  /* ── Durable offline identity ──
     The typed reg + access code are remembered across reloads, so a package
     downloaded in a LATER session (after the one-time login handoff was
     consumed) still carries the access code that sealed submissions need for
     silent re-login when the internet returns. Without this, a device that
     downloaded an exam after a reload could never auto-sync. */
  var SI_KEY = "sia_exam_identity";
  function rememberIdentity(reg, code) {
    try { localStorage.setItem(SI_KEY, JSON.stringify({ reg_number: String(reg || "").trim(), access_code: String(code || "").trim() })); } catch (e) {}
  }
  function knownIdentity(reg) {
    try {
      var id = JSON.parse(localStorage.getItem(SI_KEY) || "null");
      if (id && id.access_code && (!reg || String(id.reg_number || "").toUpperCase() === String(reg || "").toUpperCase())) return id;
    } catch (e) {}
    return null;
  }
  function backfillPkgIdentities() {
    // Devices that already downloaded packages before this fix: fill in the
    // access code from the remembered identity so their seals can sync.
    allPkgKeys().forEach(function (k) {
      var pkg = lsGet(k);
      if (pkg && pkg.student && !pkg.student.access_code) {
        var id = knownIdentity(pkg.student.reg_number);
        if (id) { pkg.student.access_code = id.access_code; lsSet(k, pkg); }
      }
    });
  }

  /* Offline answer queue (per student, per exam) — saved locally, flushed when online. */
  function offlineQueueKey(examId) { return K.offq(examId); }
  function queueOffline(examId, entry) {
    var q = lsGet(offlineQueueKey(examId)) || [];
    for (var i = 0; i < q.length; i++) {
      if (q[i].question_id === entry.question_id) { q[i] = entry; entry = null; break; }
    }
    if (entry) q.push(entry);
    lsSet(offlineQueueKey(examId), q);
  }
  function drainOfflineQueue(examId) {
    var q = lsGet(offlineQueueKey(examId)) || [];
    if (!q.length || !S.token) return Promise.resolve(0);
    return api("/school-cbt/student/sync", {
      method: "POST",
      body: { attempt_id: (lsGet(K.att(examId)) || {}).attemptId || null, exam_id: examId, answers: q, offline_sync: true, client: "desktop-offline" },
    }).then(function () { lsDel(offlineQueueKey(examId)); return q.length; });
  }
  function flushAllQueues() {
    if (!isOnline() || !currentOwner()) return;
    if (S.token) {
      listOwned("offq").forEach(function (item) {
        drainOfflineQueue(item.examId).catch(function () {});
      });
    }
    // Sealed submissions sync only for the student currently signed in. A
    // previous student's seal stays namespaced and is never replayed under
    // this student's token.
    listOwned("pending").forEach(function (item) {
      syncPendingExam(item.examId, null, { silent: true }).catch(function () {});
    });
  }
  window.addEventListener("online", function () { toast("🌐 Back online — syncing…"); flushAllQueues(); if (S.me) loadExams(); });

  window.toggleEye = function () {
    var el = $("lgCode");
    el.type = el.type === "password" ? "text" : "password";
  };
  window.retrieveDetails = function () {
    toast("Ask your school exam officer — they issued your Registration Number and Access Code.");
  };
  function logout() {
    try {
      ["attempt", "offq", "sealed"].forEach(function (kind) {
        listOwned(kind).forEach(function (item) { lsDel(item.key); });
      });
      localStorage.removeItem(SI_KEY);
    } catch (e) {}
    localStorage.removeItem(TK); localStorage.removeItem(TU);
    S.token = null; S.me = null; location.reload();
  }
  /* Exam lockdown: while a paper is running the student cannot log out or
     walk away from it. The only way out is Submit (or the server timing the
     paper out), matching the CBT rules the school sets. */
  window.examLogout = function () {
    if (R && !R.submitting) {
      toast("⚠️ You cannot log out during an examination. Submit your paper first.");
      return;
    }
    logout();
  };
  function guardExamUnload(e) {
    if (!R || R.submitting) return;
    persistAttempt();
    e.preventDefault();
    e.returnValue = "Your examination is still in progress. Leaving now ends this session.";
    return e.returnValue;
  }
  window.addEventListener("beforeunload", guardExamUnload);

  /* ── AUTO LOGOUT after submit (§24): one student per device at a time.
        On submission the device is SEALED — the student sees the completion
        screen, then the account is cleared and the login screen returns for
        the next student. Sealed submissions keep syncing in the background. ── */
  function scheduledLogout(examId, seconds) {
    setTimeout(function () {
      lsDel(K.att(examId));
      lsDel(offlineQueueKey(examId));
      toast("✓ Submitted — logging out. Hand over to the next student.");
      setTimeout(function () { logout(); }, 800);
      // sia2_pending__<reg>__<examId> + the seal stay on the device until the
      // submission syncs; pendingSealOnBoot() clears them afterwards.
    }, Math.max(4000, (seconds || 12) * 1000));
  }
  function pendingSealOnBoot() {
    listOwned("sealed").forEach(function (item) {
      if (!lsGet(K.pend(item.examId))) lsDel(item.key); // sync already finished — clear the seal
    });
  }

  $("loginForm").addEventListener("submit", function (e) {
    e.preventDefault();
    var reg = $("lgReg").value.trim(), code = $("lgCode").value.trim();
    if (!isOnline()) return offlineLogin(reg, code);
    var btn = $("lgBtn"), err = $("lgErr");
    err.style.display = "none";
    btn.disabled = true; btn.innerHTML = '<span class="spin"></span> Logging in…';
    S.loginTyped = { reg: reg, code: code };
    rememberIdentity(reg, code);
    api("/school-cbt/student/login", { method: "POST", body: { reg_number: reg, access_code: code } })
      .then(function (d) {
        S.token = d.access_token; S.me = d.student;
        localStorage.setItem(TK, S.token);
        localStorage.setItem(TU, JSON.stringify(d.student));
        migrateLegacyState();
        flushAllQueues();
        enterHome();
      })
      .catch(function (ex) {
        btn.disabled = false; btn.innerHTML = "⮕&nbsp; Login to Examination";
        var dev = findOfflineIdentity(reg);
        var networkish = !ex.status || ex.status >= 500 || /failed to fetch|networkerror|load failed|aborted/i.test(ex.message || "");
        if (dev && !isOnline()) {
          return offlineLogin(reg, code);
        }
        if (dev && networkish) {
          err.innerHTML = "Cannot reach the server — but this device holds an offline exam for <b>" + esc(reg) + "</b>. <a href='#' id='offGo' style='color:var(--blue);font-weight:700'>Continue offline →</a>";
          err.style.display = "block";
          $("offGo").onclick = function (ev) { ev.preventDefault(); offlineLogin(reg, code); };
          return;
        }
        err.textContent = ex.message || "Could not log in"; err.style.display = "block";
      });
  });

  /* ── Offline identity: a downloaded package remembers WHO downloaded it
        (reg + access code typed at login), so the device can authenticate
        the student offline later. ── */
  function findOfflineIdentity(reg) {
    var found = null;
    allPkgKeys().forEach(function (k) {
      if (found) return;
      var pkg = lsGet(k);
      if (pkg && pkg.student && String(pkg.student.reg_number || "").toUpperCase() === String(reg || "").toUpperCase()) {
        found = { examId: examIdFromPkgKey(k), student: pkg.student };
      }
    });
    return found;
  }
  function storeOfflineIdentity(pkg, typed) {
    var reg = (typed && typed.reg) || (S.me && S.me.reg_number) || "";
    var id = knownIdentity(reg);
    pkg.student = {
      reg_number: reg,
      access_code: (typed && typed.code) || (id && id.access_code) || "",
      full_name: (S.me && S.me.full_name) || "",
      class_name: (S.me && S.me.class_name) || "",
    };
    lsSet(K.pkg(pkg.exam.id), pkg);
  }
  function offlineLogin(reg, code) {
    var err = $("lgErr"), btn = $("lgBtn");
    btn.disabled = false; btn.innerHTML = "⮕&nbsp; Login to Examination";
    var dev = findOfflineIdentity(reg);
    if (!dev) { err.textContent = "This device has no offline exam for that registration number."; err.style.display = "block"; return; }
    if (String(dev.student.access_code || "").toUpperCase() !== String(code || "").toUpperCase()) {
      err.textContent = "Wrong access code for this offline examination."; err.style.display = "block"; return;
    }
    S.me = { full_name: dev.student.full_name, reg_number: dev.student.reg_number };
    S.token = null; // offline session — sealed submissions log back in to sync
    S.loginTyped = { reg: reg, code: code };
    rememberIdentity(reg, code);
    localStorage.setItem(TU, JSON.stringify(S.me));
    migrateLegacyState();
    enterHome();
    toast("📴 Offline mode — answers are saved on this device and sync automatically.");
  }

  function enterHome() {
    $("login").style.display = "none";
    $("app").classList.remove("hidden");
    $("whoBox").innerHTML = '<span class="ava">' + esc((S.me && S.me.full_name || "S").charAt(0).toUpperCase()) + '</span><span class="wname">' + esc(S.me && S.me.full_name || "") + '</span>' +
      ' <button class="btn-nav" style="padding:8px 14px;margin-left:8px" onclick="examLogout()">Log out</button>';
    renderStudent();
    loadExams();
  }
  function tryResume() {
    var u = localStorage.getItem(TU);
    if (S.token && u) { try { S.me = JSON.parse(u); migrateLegacyState(); enterHome(); } catch (e) { logout(); return; } }
    else if (!S.token && u && !isOnline()) { try { S.me = JSON.parse(u); migrateLegacyState(); enterHome(); } catch (e2) { localStorage.removeItem(TU); } }
    pendingSealOnBoot();
  }

  function fmtDur(mins) {
    var h = Math.floor(mins / 60), m = mins % 60;
    return (h ? h + " Hour" + (h > 1 ? "s" : "") + (m ? " " : "") : "") + (m || !h ? m + " Minutes" : "");
  }
  /* ── Student identity + assigned subjects ──
     Shown the moment the student logs in, before any paper opens: their name
     at the top, the subject(s) the school registered them for, then the
     Take Exam button inside each subject's card. */
  function renderStudent() {
    var me = S.me || {};
    var name = String(me.full_name || "Student").trim() || "Student";
    var ava = $("meAva"), nm = $("meName"), meta = $("meMeta");
    if (ava) ava.textContent = (name.charAt(0) || "S").toUpperCase();
    if (nm) nm.textContent = name;
    if (meta) meta.textContent = [
      me.reg_number ? "Reg No: " + me.reg_number : "",
      me.class_name || "",
    ].filter(Boolean).join(" · ");
  }
  function renderSubjectChips(subjects) {
    var box = $("subjChips");
    if (!box) return;
    var seen = {}, out = [];
    (subjects || []).forEach(function (s) {
      var t = String(s == null ? "" : s).trim();
      if (!t) return;
      var k = t.toLowerCase();
      if (seen[k]) return;
      seen[k] = 1; out.push(t);
    });
    box.innerHTML = out.length
      ? out.map(function (t) { return '<span class="chip">' + esc(t) + '</span>'; }).join("")
      : '<span class="chip empty">No subject assigned yet — contact your school exam officer.</span>';
  }

  function loadExams() {
    if (!S.token) { renderOfflineExams(); return; }
    api("/school-cbt/student/my-exams").then(function (d) {
      S.exams = d.exams || [];
      renderStudent();
      renderSubjectChips(S.exams.map(function (x) { return x.subject; }));
      // A granted retake invalidates anything cached on this device: drop the
      // old attempt and the old downloaded paper so the next start/download
      // gets a fresh randomized set of questions. Clear it exactly once so a
      // freshly downloaded paper is not wiped on the next refresh.
      S.exams.forEach(function (x) {
        var rk = K.retake(x.id);
        if (x.retake_granted) {
          if (!lsGet(rk)) {
            lsDel(K.att(x.id));
            lsDel(K.pkg(x.id));
            lsSet(rk, true);
          }
        } else {
          lsDel(rk);
        }
      });
      $("examGrid").innerHTML = S.exams.length ? S.exams.map(examCard).join("") : '<div class="ecard">No examinations assigned to you yet.</div>';
      flushAllQueues();
    }).catch(function (e) {
      if (!isOnline()) renderOfflineExams();
      else $("examGrid").innerHTML = '<div class="ecard">' + esc(e.message) + '</div>';
    });
  }
  function examCard(x) {
    var mode = (x.exam_mode || "ONLINE").toUpperCase();
    var pill = '<span class="mode-pill ' + mode.toLowerCase() + '">' + (mode === "ONLINE" ? "🌐" : mode === "OFFLINE" ? "⬇" : "🔄") + " " + mode + "</span>";
    var pkg = lsGet(K.pkg(x.id));
    if (pkg) pill += ' <span class="mode-pill offline">📥 On this device</span>';
    var body = "";
    var retake = !!x.retake_granted;
    if (retake) {
      // A granted retake is a NEW sitting: the school already cleared the old
      // attempt/result, so the card must offer a way back in even while the
      // list still reports the last sitting as submitted.
      body = '<div class="okrow" style="color:var(--warn)">↻ Retake approved — sit this examination again</div>' +
        (x.needs_download
          ? '<button class="btn-go dlbtn" onclick="downloadExam(\'' + x.id + '\')">⬇ Download Examination</button>'
          : '<button class="btn-go" onclick="openExam(\'' + x.id + '\')">Take Exam</button>');
    } else if (x.attempt_status === "submitted") {
      body = '<div class="okrow">✓ Completed</div>';
      if (x.result) body += '<div class="scorecard">Score: ' + esc(x.result.final_score) + " / " + esc(x.result.total_mark) + " (" + esc(x.result.grade) + ")</div>";
      else body += '<div class="scorecard" style="background:var(--warnbg);color:var(--warn)">Result waiting for your school to publish</div>';
    } else if (x.needs_download) {
      body = '<button class="btn-go dlbtn" onclick="downloadExam(\'' + x.id + '\')">⬇ Download Examination</button>';
    } else {
      body = '<button class="btn-go" onclick="openExam(\'' + x.id + '\')">Take Exam</button>';
    }
    if (!x.window_open && !retake && x.attempt_status !== "submitted") {
      body = '<div class="okrow" style="color:var(--warn)">⏰ Not available yet — check your exam date</div>';
    }
    return '<div class="ecard">' +
      '<h3>' + esc(x.subject) + '</h3>' +
      '<div class="esub">' + esc(x.class_name) + (x.term ? " · " + esc(x.term) : "") + (x.session ? " · " + esc(x.session) : "") + '</div>' +
      '<div class="emeta"><span><b>' + x.questions + '</b> Questions</span><span><b>' + fmtDur(x.duration_minutes) + '</b></span><span>Total Mark: <b>' + x.total_mark + '</b></span></div>' +
      pill + body + '</div>';
  }
  /* Offline home: everything downloaded on this device for THIS student + pending syncs. */
  function renderOfflineExams() {
    var rows = [];
    var subjects = [];
    renderStudent();
    listOwned("exam_pkg").forEach(function (item) {
      var examId = item.examId;
      var pkg = lsGet(item.key); if (!pkg || !pkg.exam) return;
      subjects.push(pkg.exam.subject || pkg.exam.title);
      var pend = lsGet(K.pend(examId));
      var att = lsGet(K.att(examId));
      var st = pend ? '<div class="scorecard" style="background:var(--warnbg);color:var(--warn)">⏳ Completed — waiting for secure sync</div>'
        : '<button class="btn-go" onclick="openExamOffline(\'' + examId + '\')">' + (att ? "Continue Exam" : "Take Exam") + " (offline)</button>";
      rows.push('<div class="ecard"><h3>' + esc(pkg.exam.subject || pkg.exam.title) + '</h3>' +
        '<div class="esub">' + esc(pkg.exam.class_name || "") + '</div>' +
        '<div class="emeta"><span><b>' + (pkg.questions || []).length + '</b> Questions</span><span><b>' + fmtDur(pkg.exam.duration_minutes) + '</b></span><span>Total Mark: <b>' + pkg.exam.total_mark + '</b></span></div>' +
        '<span class="mode-pill offline">📴 Offline — on this device</span>' + st + '</div>');
    });
    renderSubjectChips(subjects);
    $("examGrid").innerHTML = rows.length ? rows.join("") :
      '<div class="ecard">You are offline and this device has no downloaded examinations.<br/><br/>Connect to the internet once, log in, and press <b>⬇ Download Examination</b> — after that the exam works fully offline.</div>';
  }

  window.downloadExam = function (examId) {
    toast("Downloading examination…");
    api("/school-cbt/student/exams/" + examId + "/download", { method: "POST" }).then(function (pkg) {
      storeOfflineIdentity(pkg, S.loginTyped || {});
      lsSet(K.pkg(examId), pkg);
      loadExams();
      toast("✓ Exam downloaded, verified and ready — works offline now");
    }).catch(function (e) { toast("⚠️ " + e.message); });
  };

  /* ══ CBT RUNNER — online and offline share one code path ══ */
  var R = null; // active runner state

  /* A second tap while /start is still loading used to open the same paper
     twice, leaving two clocks on it (double-speed countdown). */
  var openingExam = false;

  window.openExam = function (examId) {
    if (openingExam) return;
    var pkg = lsGet(K.pkg(examId));
    if ((!isOnline() || !S.token) && pkg) return openExamOffline(examId);
    if (!isOnline()) { toast("You are offline — only downloaded exams can open."); return; }
    openingExam = true;
    // Always let the server decide which attempt is live. Resuming from a
    // local cached attempt used to hide a granted retake (the old paper kept
    // reappearing). /start returns the in-progress attempt + saved answers.
    api("/school-cbt/student/exams/" + examId + "/start", { method: "POST" }).then(function (d) {
      openingExam = false;
      R = {
        attemptId: d.attempt_id,
        exam: d.exam,
        seconds: d.seconds_remaining,
        questions: d.questions,
        idx: 0,
        answers: {},
        flags: {},
        pkgExamId: examId,
        offline: false,
      };
      d.questions.forEach(function (q) {
        if (q.saved_answer) R.answers[q.id] = q.saved_answer;
        if (q.is_flagged) R.flags[q.id] = true;
      });
      persistAttempt();
      startRunner();
    }).catch(function (e) { openingExam = false; toast("⚠️ " + e.message); });
  };

  /* Offline start: run entirely from the downloaded package. The server
     attempt is created by /sync (start_offline) when internet returns. */
  window.openExamOffline = function (examId) {
    var pkg = lsGet(K.pkg(examId));
    if (!pkg) { toast("Package missing on this device."); return; }
    var att = lsGet(K.att(examId));
    if (att && att.questions) {
      R = att; R.idx = R.idx || 0; startRunner(); return;
    }
    R = {
      attemptId: null,
      exam: pkg.exam,
      seconds: (pkg.exam.duration_minutes || 60) * 60,
      questions: pkg.questions,
      idx: 0,
      answers: {},
      flags: {},
      pkgExamId: examId,
      offline: true,
      startedAt: new Date().toISOString(),
    };
    persistAttempt();
    startRunner();
    toast("📴 Offline exam started — everything saves on this device.");
  };

  function persistAttempt() {
    if (!R) return;
    lsSet(K.att(R.pkgExamId || R.exam.id), {
      attemptId: R.attemptId, exam: R.exam, seconds: R.seconds, questions: R.questions,
      idx: R.idx, answers: R.answers, flags: R.flags, offline: !!R.offline, startedAt: R.startedAt,
    });
  }

  function startRunner() {
    $("home").classList.add("hidden");
    $("exam").classList.remove("hidden");
    $("qSubject").textContent = R.exam.subject;
    var offlineTag = R.offline || !S.token ? " · 📴 Offline mode" : "";
    $("qSub").textContent = R.exam.title + " · " + R.questions.length + " Questions · " + fmtDur(R.exam.duration_minutes) + offlineTag;
    if (!R.exam.allow_flagging) $("flagBtn").style.display = "none";
    buildPalette();
    renderQ();
    R.submitting = false;
    startExamClock();
  }

  /* ONE clock for the whole page, driven by the real time.
     The interval id used to live on the runner (R._th): opening a paper
     replaced that object, so the previous interval was never cleared and two
     clocks ate the countdown (double speed). Reading what is left from a
     wall-clock deadline also keeps the timer honest when the window is
     throttled or the machine sleeps. */
  var examClockId = null;
  var examDeadlineAt = 0;

  function startExamClock() {
    stopExamClock();
    if (!R) return;
    if (!(R.seconds > 0)) R.seconds = Math.max(60, ((R.exam && R.exam.duration_minutes) || 60) * 60);
    examDeadlineAt = Date.now() + R.seconds * 1000;
    renderClock();
    examClockId = setInterval(renderClock, 1000);
  }

  function stopExamClock() {
    if (examClockId) { clearInterval(examClockId); examClockId = null; }
  }

  function renderClock() {
    if (!R) { stopExamClock(); return; }
    var left = Math.max(0, Math.round((examDeadlineAt - Date.now()) / 1000));
    var prev = R.seconds;
    R.seconds = left;
    if (left !== prev && left % 15 === 0) persistAttempt();
    if (left <= 0) {
      stopExamClock();
      persistAttempt();
      toast("Time is up — submitting…");
      doSubmit(true);
      return;
    }
    var h = Math.floor(left / 3600), m = Math.floor((left % 3600) / 60), s = left % 60;
    var p = function (n) { return (n < 10 ? "0" : "") + n; };
    $("timer").textContent = p(h) + ":" + p(m) + ":" + p(s);
    if (left === 300) toast("⏰ 5 minutes remaining!");
  }
  function renderQ() {
    var q = R.questions[R.idx];
    $("qNum").textContent = "Question " + (R.idx + 1) + " of " + R.questions.length;
    $("qText").innerHTML = mathHtml(q.question_text);
    $("flagBtn").classList.toggle("on", !!R.flags[q.id]);
    $("flagBtn").innerHTML = R.flags[q.id] ? "⚑ Flagged ✓" : "⚑ Flag Question";
    $("btnPrev").style.display = R.exam.allow_previous === false && R.idx === 0 ? "none" : "";
    $("qOpts").innerHTML = (q.options || []).map(function (o) {
      var sel = R.answers[q.id] === o.label;
      return '<div class="opt' + (sel ? " sel" : "") + '" onclick="pick(\'' + o.label + '\')">' +
        '<span class="radio"></span><span class="ol">' + esc(o.label) + "</span><span>" + mathHtml(o.text) + "</span></div>";
    }).join("");
    buildPalette();
  }
  window.pick = function (label) {
    var q = R.questions[R.idx];
    R.answers[q.id] = label;
    saveAnswer(q.id, label);
    renderQ();
  };
  function saveAnswer(qid, answer) {
    if (R.offline || !S.token || !isOnline()) {
      queueOffline(R.pkgExamId, { question_id: qid, answer: answer });
      return;
    }
    api("/school-cbt/student/answers", { method: "POST", body: { attempt_id: R.attemptId, question_id: qid, answer: answer } })
      .catch(function () { queueOffline(R.pkgExamId, { question_id: qid, answer: answer }); });
  }
  window.toggleFlag = function () {
    var q = R.questions[R.idx];
    R.flags[q.id] = !R.flags[q.id];
    if (!R.offline && S.token && isOnline()) {
      api("/school-cbt/student/answers", { method: "POST", body: { attempt_id: R.attemptId, question_id: q.id, is_flagged: R.flags[q.id] } })
        .catch(function () { queueOffline(R.pkgExamId, { question_id: q.id, is_flagged: R.flags[q.id] }); });
    } else {
      queueOffline(R.pkgExamId, { question_id: q.id, is_flagged: R.flags[q.id] });
    }
    renderQ();
  };
  window.move = function (dir) {
    var n = R.idx + dir;
    if (n < 0 || n >= R.questions.length) { if (n >= R.questions.length) openSummary(); return; }
    R.idx = n;
    persistAttempt();
    renderQ();
  };
  function buildPalette() {
    $("palette").innerHTML = R.questions.map(function (q, i) {
      var cls = "pal";
      if (i === R.idx) cls += " cur";
      else if (R.answers[q.id]) cls += " ans";
      if (R.flags[q.id]) cls += " mk";
      return '<button class="' + cls + '" onclick="jump(' + i + ')">' + (i + 1) + "</button>";
    }).join("");
  }
  window.jump = function (i) { R.idx = i; persistAttempt(); renderQ(); };

  /* ── SUBMIT FLOW (§22) ── */
  window.openSummary = function () {
    var total = R.questions.length;
    var answered = R.questions.filter(function (q) { return R.answers[q.id]; }).length;
    var marked = R.questions.filter(function (q) { return R.flags[q.id]; }).length;
    var b = document.createElement("div"); b.className = "mback"; b.id = "sumM";
    b.innerHTML = '<div class="mmodal"><h3>Examination Summary</h3>' +
      '<div class="sumrow"><span>Total Questions</span><b>' + total + "</b></div>" +
      '<div class="sumrow"><span>Answered</span><b style="color:var(--ok)">' + answered + "</b></div>" +
      '<div class="sumrow"><span>Not Answered</span><b style="color:var(--bad)">' + (total - answered) + "</b></div>" +
      '<div class="sumrow" style="border:none"><span>Marked for Review</span><b style="color:var(--warn)">' + marked + "</b></div>" +
      '<div class="mnote">Are you sure you want to submit? You will not be able to change your answers after final submission.</div>' +
      '<div class="macts"><button class="btn-m" id="sumCancel">Review Answers</button><button class="btn-m danger" id="sumGo">Submit</button></div></div>';
    document.body.appendChild(b);
    $("sumCancel").onclick = function () { b.remove(); };
    $("sumGo").onclick = function () { b.remove(); doSubmit(false); };
  };
  function allAnswers() {
    return R.questions.map(function (q) {
      var item = { question_id: q.id };
      if (R.answers[q.id]) item.answer = R.answers[q.id];
      if (R.flags[q.id]) item.is_flagged = true;
      return item;
    }).filter(function (it) { return it.answer || it.is_flagged; });
  }
  function doSubmit(auto) {
    var examId = R.pkgExamId;
    stopExamClock();
    // Mark the paper as handed in BEFORE the network call so the unload guard
    // and the auto-logout after submission are not blocked by the lockdown.
    R.submitting = true;
    var payload = {
      attempt_id: R.attemptId,
      is_auto_submit: !!auto,
      client: "desktop-portal",
      started_at: R.startedAt || null,
      submitted_at: new Date().toISOString(),
      answers: allAnswers(),
    };
    if (!S.token || !isOnline()) { showOfflineWait(payload); return; }
    var flush = drainOfflineQueue(examId).catch(function () {});
    flush.then(function () {
      return api("/school-cbt/student/exams/" + R.exam.id + "/submit", { method: "POST", body: payload });
    }).then(function (d) {
      lsDel(K.att(examId));
      lsDel(offlineQueueKey(examId));
      showCompletion(d);
    }).catch(function () { showOfflineWait(payload); });
  }
  function showOfflineWait(payload) {
    // §23 — seal the FULL submission (every answer) on the device; it syncs
    // automatically when the network returns, then the device logs out.
    var examId = R.pkgExamId;
    payload.owner = currentOwner();
    payload.reg_number = (S.me && S.me.reg_number) || "";
    lsSet(K.pend(examId), payload);
    lsSet(K.seal(examId), { at: payload.submitted_at, owner: payload.owner });
    stopExamClock();
    persistAttempt();
    var b = document.createElement("div"); b.className = "mback"; b.id = "pendModal";
    b.innerHTML = '<div class="mmodal"><h3>Examination Completed</h3>' +
      '<p style="font-size:14.5px;line-height:1.6">Your answers have been securely saved on this device.<br/><br/>' +
      (isOnline() ? "Finalizing your submission…" : "Internet connection is currently unavailable.") +
      '<br/>Your examination will be securely synchronized when a connection becomes available.</p>' +
      '<div class="syncbox wait" id="syncBox">STATUS: Waiting for Secure Sync…</div>' +
      '<div class="macts"><button class="btn-m primary" id="syncClose">OK</button></div></div>';
    document.body.appendChild(b);
    $("syncClose").onclick = function () { b.remove(); scheduledLogout(examId, 6); };
    watchSync(payload);
  }
  function watchSync(payload) {
    var tries = 0;
    var examId = R ? R.pkgExamId : payload.exam_id;
    var h = setInterval(function () {
      tries++;
      var box = $("syncBox");
      if (!box) { clearInterval(h); return; }
      box.textContent = "Connecting…";
      syncPendingExam(examId, payload).then(function () {
        clearInterval(h);
        lsDel(K.att(examId));
        lsDel(offlineQueueKey(examId));
        lsDel(K.seal(examId));
        box.className = "syncbox done";
        box.textContent = "✓ Connecting… Verifying examination… Uploading answers… Submission Successful";
        setTimeout(function () { var m = $("pendModal"); if (m) m.remove(); scheduledLogout(examId, 8); }, 1600);
      }).catch(function () {
        if (box) box.textContent = "STATUS: Waiting for Secure Sync…";
        if (tries > 60) clearInterval(h);
      });
    }, 8000);
  }
  function sealAlreadyCounted(ex) {
    // The school already counted this exam for the student (submitted on
    // another device, or an old seal after a retake) — stop retrying forever.
    return !!ex && (ex.status === 403 || ex.status === 409) && /already taken|already submitted/i.test(ex.message || "");
  }
  function clearSeal(examId) {
    lsDel(K.pend(examId));
    lsDel(K.seal(examId));
  }
  function syncPendingExam(examId, payloadOverride, opts) {
    opts = opts || {};
    var pend = payloadOverride || lsGet(K.pend(examId));
    if (!pend) return Promise.reject(new Error("nothing pending"));
    // Never upload another student's sealed answers under the current login.
    var pendOwner = normOwner(pend.owner || pend.reg_number || "");
    if (!currentOwner() || (pendOwner && pendOwner !== currentOwner())) {
      return Promise.reject(new Error("submission belongs to another student"));
    }
    var body = {
      attempt_id: pend.attempt_id || null,
      exam_id: examId,
      start_offline: !pend.attempt_id,
      answers: pend.answers || [],
      submit: true,
      is_auto_submit: !!pend.is_auto_submit,
      started_at: pend.started_at || null,
      submitted_at: pend.submitted_at || null,
      client: "desktop-offline",
    };
    if (!S.token) {
      // Offline session — log back in silently with the device identity, sync, logout.
      var ident = (S.me && S.me.reg_number) || (lsGet(TU) || {}).reg_number || "";
      var dev = findOfflineIdentity(ident);
      if (!dev) {
        // Session was cleared (e.g. post-submit auto-logout): the downloaded
        // package for THIS exam carries the student's reg number + access code.
        var ownPkg = lsGet(K.pkg(examId));
        if (ownPkg && ownPkg.student && ownPkg.student.reg_number) {
          dev = { examId: examId, student: ownPkg.student };
        }
      }
      if (dev && dev.student && !dev.student.access_code) {
        var kid = knownIdentity(dev.student.reg_number);
        if (kid) dev.student.access_code = kid.access_code;
      }
      if (!dev || !dev.student.access_code) return Promise.reject(new Error("no offline identity"));
      return api("/school-cbt/student/login", { method: "POST", body: { reg_number: dev.student.reg_number, access_code: dev.student.access_code } })
        .then(function (d) {
          S.token = d.access_token;
          localStorage.setItem(TK, S.token);
          return api("/school-cbt/student/sync", { method: "POST", body: body });
        })
        .then(function () { clearSeal(examId); if (!opts.silent) logout(); })
        .catch(function (ex) { if (sealAlreadyCounted(ex)) { clearSeal(examId); return; } throw ex; });
    }
    return api("/school-cbt/student/sync", { method: "POST", body: body }).then(function () {
      clearSeal(examId);
    }).catch(function (ex) { if (sealAlreadyCounted(ex)) { clearSeal(examId); return; } throw ex; });
  }
  function showCompletion(d) {
    var s = (d && d.summary) || {};
    var b = document.createElement("div"); b.className = "mback";
    var scoreHTML = "";
    if (s.final_score != null) {
      scoreHTML = '<div class="sumrow"><span>Your Score</span><b style="color:var(--ok)">' + s.final_score + " / " + s.total_mark + " (" + esc(s.grade || "") + ")</b></div>";
    } else {
      scoreHTML = '<div class="sumrow"><span>Result</span><b style="color:var(--warn)">Calculated — ready for your school to publish</b></div>';
    }
    b.innerHTML = '<div class="mmodal"><h3>✅ Examination Submitted</h3>' +
      '<div class="sumrow"><span>Questions</span><b>' + (s.total_questions != null ? s.total_questions : (R ? R.questions.length : 0)) + "</b></div>" +
      '<div class="sumrow"><span>Answered</span><b>' + (s.answered != null ? s.answered : answeredCount()) + "</b></div>" +
      scoreHTML +
      '<div class="mnote">' + esc((d && d.message) || "Submitted successfully. You will be logged out automatically.") + "</div>" +
      '<div class="macts"><button class="btn-m primary" id="doneGo">Done</button></div></div>';
    document.body.appendChild(b);
    scheduledLogout(R ? R.pkgExamId : null, 12);
    $("doneGo").onclick = function () { b.remove(); logout(); };
  }
  function answeredCount() { return R ? R.questions.filter(function (q) { return R.answers[q.id]; }).length : 0; }
  window.goHome = function () {
    if (R && !R.submitting) {
      toast("⚠️ Your examination is in progress — submit it before leaving.");
      openSummary();
      return;
    }
    stopExamClock();
    if (R) persistAttempt();
    R = null;
    $("exam").classList.add("hidden");
    $("home").classList.remove("hidden");
    loadExams();
  };

  /* boot */
  // Consume the credentials typed on the auth page's Exam tab (index.html),
  // so packages downloaded after that login still carry the offline identity
  // (reg + access code) needed for offline re-login and silent sync.
  try {
    var handoff = localStorage.getItem("sia_exam_login_typed");
    if (handoff) {
      S.loginTyped = JSON.parse(handoff);
      if (S.loginTyped && S.loginTyped.reg) rememberIdentity(S.loginTyped.reg, S.loginTyped.code);
      if (!S.me) {
        try { S.me = JSON.parse(localStorage.getItem(TU) || "null"); } catch (e2) {}
      }
      if (S.me) localStorage.removeItem("sia_exam_login_typed"); // consumed
    }
  } catch (e) {}
  tryResume();
  backfillPkgIdentities();
  flushAllQueues();
})();
