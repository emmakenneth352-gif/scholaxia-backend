(function () {
  'use strict';

  function $(id) { return document.getElementById(id); }

  function send(message) {
    return new Promise(function (resolve) {
      try {
        chrome.runtime.sendMessage(message, function (response) {
          void chrome.runtime.lastError;
          resolve(response || {});
        });
      } catch (e) {
        resolve({ ok: false });
      }
    });
  }

  function renderSites(sites) {
    var box = $('siteChips');
    box.textContent = '';
    sites = Array.isArray(sites) ? sites : [];
    if (!sites.length) {
      var empty = document.createElement('span');
      empty.className = 'chip';
      empty.textContent = 'No approved sites yet';
      box.appendChild(empty);
      return;
    }
    var max = 8;
    sites.slice(0, max).forEach(function (domain) {
      var chip = document.createElement('span');
      chip.className = 'chip';
      chip.textContent = domain;
      box.appendChild(chip);
    });
    if (sites.length > max) {
      var more = document.createElement('span');
      more.className = 'chip more';
      more.textContent = '+' + (sites.length - max) + ' more';
      box.appendChild(more);
    }
  }

  document.addEventListener('DOMContentLoaded', function () {
    send({ type: 'sl:state' }).then(function (state) {
      if (!state || !state.ok) return;
      var stats = state.stats || {};
      var by = stats.byCategory || {};
      $('totalBlocked').textContent = String(stats.total || 0);
      $('countSocial').textContent = String(by.social || 0);
      $('countAdult').textContent = String(by.adult || 0);
      $('countAds').textContent = String(by.ads || 0);
      $('countVideo').textContent = String(by.video || 0);
      $('countYoutube').textContent = String(by.youtube || 0);
      renderSites(state.allowedSites || []);
    });

    $('studySearchBtn').addEventListener('click', function () {
      chrome.tabs.create({ url: chrome.runtime.getURL('youtube-study.html') });
      window.close();
    });

    $('optionsBtn').addEventListener('click', function () {
      chrome.runtime.openOptionsPage();
      window.close();
    });
  });
})();
