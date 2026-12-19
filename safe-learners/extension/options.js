(function () {
  'use strict';

  var E = window.SLPolicyEngine;
  var textarea = document.getElementById('allowedSites');
  var statusBox = document.getElementById('statusBox');
  var statsBox = document.getElementById('statsBox');

  function send(message) {
    return new Promise(function (resolve) {
      try {
        chrome.runtime.sendMessage(message, function (response) {
          void chrome.runtime.lastError;
          resolve(response || {});
        });
      } catch (e) {
        resolve({ ok: false, error: String(e && e.message || e) });
      }
    });
  }

  function showStatus(message, warn) {
    statusBox.textContent = message;
    statusBox.className = warn ? 'status warn' : 'status';
    statusBox.hidden = false;
  }

  function renderStats(stats) {
    stats = stats || {};
    var by = stats.byCategory || {};
    var rows = [
      ['Total blocked', stats.total || 0],
      ['Social media', by.social || 0],
      ['Adult content', by.adult || 0],
      ['Ads', by.ads || 0],
      ['Video sites', by.video || 0],
      ['YouTube filter', by.youtube || 0]
    ];
    statsBox.textContent = '';
    rows.forEach(function (row) {
      var div = document.createElement('div');
      div.className = 'stat';
      var b = document.createElement('b');
      b.textContent = String(row[1]);
      var small = document.createElement('small');
      small.textContent = row[0];
      div.appendChild(b);
      div.appendChild(small);
      statsBox.appendChild(div);
    });
  }

  function load() {
    send({ type: 'sl:state' }).then(function (state) {
      if (!state || !state.ok) {
        showStatus('Could not load settings: ' + ((state && state.error) || 'unknown error'), true);
        return;
      }
      textarea.value = (state.allowedSites || []).join('\n');
      renderStats(state.stats);
    });
  }

  document.getElementById('saveBtn').addEventListener('click', function () {
    var parsed = E.normalizeDomainList(textarea.value);
    var button = this;
    button.disabled = true;
    send({ type: 'sl:setAllowedSites', sites: parsed.domains }).then(function (result) {
      button.disabled = false;
      if (!result || !result.ok) {
        showStatus('Could not save: ' + ((result && result.error) || 'unknown error'), true);
        return;
      }
      textarea.value = (result.allowedSites || []).join('\n');
      var message = 'Saved ' + (result.allowedSites || []).length + ' approved study site(s). Open tabs use the new list immediately.';
      if (result.invalid && result.invalid.length) {
        showStatus(message + ' Ignored invalid entries: ' + result.invalid.join(', '), true);
      } else if (parsed.invalid.length) {
        showStatus(message + ' Ignored invalid entries: ' + parsed.invalid.join(', '), true);
      } else {
        showStatus(message, false);
      }
    });
  });

  document.getElementById('resetSitesBtn').addEventListener('click', function () {
    send({ type: 'sl:resetAllowedSites' }).then(function (result) {
      if (!result || !result.ok) {
        showStatus('Could not restore defaults.', true);
        return;
      }
      textarea.value = (result.allowedSites || []).join('\n');
      showStatus('Restored the default approved study sites.', false);
    });
  });

  document.getElementById('resetStatsBtn').addEventListener('click', function () {
    send({ type: 'sl:resetStats' }).then(function (result) {
      if (!result || !result.ok) {
        showStatus('Could not clear counters.', true);
        return;
      }
      renderStats({});
      showStatus('Blocked counters were cleared.', false);
    });
  });

  load();
})();
