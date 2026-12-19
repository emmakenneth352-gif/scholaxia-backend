(function () {
  'use strict';

  var E = window.SLPolicyEngine;
  var DATA = window.SL_POLICY_DATA;
  if (!E || !DATA) return;

  var input = document.getElementById('queryInput');
  var form = document.getElementById('searchForm');
  var errorBox = document.getElementById('errorBox');
  var notice = document.getElementById('notice');
  var siteChips = document.getElementById('siteChips');

  function showError(message) {
    errorBox.textContent = message;
    errorBox.hidden = false;
  }
  function clearError() {
    errorBox.textContent = '';
    errorBox.hidden = true;
  }

  function report(detail) {
    try {
      chrome.runtime.sendMessage({ type: 'sl:reportBlocked', category: 'youtube', detail: detail }, function () {
        void chrome.runtime.lastError;
      });
    } catch (e) { /* ignore */ }
  }

  function runSearch(rawQuery) {
    var query = String(rawQuery || '').replace(/\s+/g, ' ').trim();
    if (!query) {
      showError('Type an educational topic first, for example "algebra tutorial" or "photosynthesis lesson".');
      input.focus();
      return;
    }
    var result = E.classifyYouTubeQuery(query);
    if (!result.allowed) {
      showError(
        'Search blocked: YouTube is limited to educational videos. Name a school subject, exam or lesson. ' +
        'For example: "algebra tutorial", "photosynthesis lesson", "WAEC physics revision" or "English grammar".'
      );
      report({ query: query.slice(0, 180), reason: result.reason || 'not_educational', url: 'youtube-study' });
      return;
    }
    clearError();
    window.location.href = E.buildYouTubeSearchUrl(query);
  }

  form.addEventListener('submit', function (event) {
    event.preventDefault();
    runSearch(input.value);
  });

  input.addEventListener('input', clearError);

  var chips = document.querySelectorAll('#sampleChips .chip');
  for (var i = 0; i < chips.length; i++) {
    chips[i].addEventListener('click', function (event) {
      var q = event.currentTarget.getAttribute('data-q') || '';
      input.value = q;
      runSearch(q);
    });
  }

  // Show a helpful notice when redirected from a blocked YouTube page.
  try {
    var params = new URLSearchParams(String(window.location.hash || '').replace(/^#/, ''));
    var reason = params.get('reason');
    if (reason) {
      var messages = {
        home: 'YouTube home was blocked. Use the study search below to find an educational video.',
        search_home: 'The empty YouTube search page was blocked. Type an educational topic below.',
        non_educational_search: 'That YouTube search is not educational. YouTube is limited to educational videos. Type a school subject or exam topic below.',
        non_educational_video: 'That video is not on the educational list. Search for a lesson or school topic below.',
        non_educational_playlist: 'That playlist is not on the educational list. Search for a lesson or school topic below.',
        shorts: 'YouTube Shorts are blocked. Search for an educational lesson below.',
        feed: 'YouTube feeds are blocked. Search for an educational lesson below.',
        youtube_music: 'YouTube Music is blocked. YouTube is limited to educational videos.'
      };
      notice.textContent = messages[reason] || 'YouTube is limited to educational videos. Use the study search below.';
      notice.hidden = false;
    }
  } catch (e) { /* ignore */ }

  function renderSites(sites) {
    siteChips.textContent = '';
    sites = Array.isArray(sites) ? sites : [];
    if (!sites.length) {
      var empty = document.createElement('span');
      empty.className = 'chip';
      empty.textContent = 'No approved study sites yet';
      siteChips.appendChild(empty);
      return;
    }
    sites.forEach(function (domain) {
      var link = document.createElement('a');
      link.className = 'chip';
      link.href = 'https://' + domain;
      link.target = '_blank';
      link.rel = 'noopener';
      link.textContent = domain;
      siteChips.appendChild(link);
    });
  }

  renderSites(DATA.allowedSites || []);
  try {
    chrome.storage.local.get({ allowedSites: DATA.allowedSites || [] }, function (stored) {
      void chrome.runtime.lastError;
      renderSites((stored && stored.allowedSites) || DATA.allowedSites || []);
    });
  } catch (e) { /* ignore */ }
})();
