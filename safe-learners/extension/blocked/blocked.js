(function () {
  'use strict';

  var DATA = window.SL_POLICY_DATA || {};
  var E = window.SLPolicyEngine;
  var category = document.body.getAttribute('data-category') || 'general';
  var meta = null;
  if (DATA.categories && DATA.categories[category]) meta = DATA.categories[category];
  else if (category === 'youtube' && DATA.youtube && DATA.youtube.category) meta = DATA.youtube.category;
  if (!meta) {
    meta = {
      title: 'This website is blocked',
      shortTitle: 'School policy',
      reason: 'This website is not allowed on this school computer. Go back to your study work.'
    };
  }

  function $(id) { return document.getElementById(id); }

  var titleEl = $('blockTitle');
  var reasonEl = $('blockReason');
  var labelEl = $('catLabel');
  document.title = meta.title + ' — Safe Learners';
  if (titleEl) titleEl.textContent = meta.title;
  if (labelEl) labelEl.textContent = meta.shortTitle || 'School policy';

  var hashParams;
  try { hashParams = new URLSearchParams(String(window.location.hash || '').replace(/^#/, '')); }
  catch (e) { hashParams = new URLSearchParams(''); }

  var reason = meta.reason;
  if (category === 'youtube') {
    var reasonCode = hashParams.get('reason') || '';
    var extra = '';
    if (reasonCode === 'non_educational_search' && hashParams.get('q')) {
      extra = ' Blocked search: "' + hashParams.get('q').slice(0, 120) + '".';
    } else if (reasonCode === 'non_educational_video' && hashParams.get('title')) {
      extra = ' Blocked video: "' + hashParams.get('title').slice(0, 120) + '".';
    } else if (reasonCode === 'non_educational_playlist' && hashParams.get('title')) {
      extra = ' Blocked playlist: "' + hashParams.get('title').slice(0, 120) + '".';
    } else if (reasonCode === 'shorts') {
      extra = ' YouTube Shorts are blocked.';
    } else if (reasonCode === 'feed') {
      extra = ' YouTube home feeds, Trending, Gaming and Playables are blocked.';
    } else if (reasonCode === 'youtube_music') {
      extra = ' YouTube Music is blocked.';
    }
    reason += extra;
  }
  if (reasonEl) reasonEl.textContent = reason;

  // Count DNR-blocked navigations (the guard already reports its own blocks via src=guard).
  try {
    var isKnownCategory = !!(DATA.categories && DATA.categories[category]) ||
      (category === 'youtube' && DATA.youtube && DATA.youtube.category);
    var reportedByGuard = hashParams.get('src') === 'guard';
    if (isKnownCategory && !reportedByGuard) {
      chrome.runtime.sendMessage({
        type: 'sl:reportBlocked',
        category: category,
        detail: { reason: 'blocked_page' }
      }, function () { void chrome.runtime.lastError; });
    }
  } catch (e) { /* ignore */ }

  // Back button: return to the previous study page when possible.
  var backBtn = $('backBtn');
  if (backBtn) {
    backBtn.addEventListener('click', function () {
      if (window.history.length > 1) window.history.back();
      else window.close();
    });
  }

  // Educational YouTube search on the blocked YouTube page.
  var searchForm = $('blockSearchForm');
  var queryInput = $('blockQueryInput');
  var searchError = $('blockError');
  function showBlockError(message) {
    if (!searchError) return;
    searchError.textContent = message;
    searchError.hidden = false;
  }
  if (searchForm && queryInput && E) {
    queryInput.addEventListener('input', function () {
      if (searchError) {
        searchError.textContent = '';
        searchError.hidden = true;
      }
    });
    searchForm.addEventListener('submit', function (event) {
      event.preventDefault();
      var query = String(queryInput.value || '').replace(/\s+/g, ' ').trim();
      if (!query) {
        showBlockError('Type an educational topic first, for example "algebra tutorial".');
        queryInput.focus();
        return;
      }
      var result = E.classifyYouTubeQuery(query);
      if (!result.allowed) {
        showBlockError('That search is not educational. YouTube is limited to school subjects, exam topics and lessons.');
        try {
          chrome.runtime.sendMessage({
            type: 'sl:reportBlocked', category: 'youtube',
            detail: { query: query.slice(0, 180), reason: result.reason || 'not_educational', url: 'blocked-youtube' }
          }, function () { void chrome.runtime.lastError; });
        } catch (e) { /* ignore */ }
        return;
      }
      window.location.href = E.buildYouTubeSearchUrl(query);
    });
  }

  function renderSites(sites) {
    var box = $('siteList');
    if (!box) return;
    box.textContent = '';
    sites = Array.isArray(sites) ? sites : [];
    if (!sites.length) {
      var empty = document.createElement('span');
      empty.className = 'chip empty';
      empty.textContent = 'No approved study sites yet. Ask your school admin.';
      box.appendChild(empty);
      return;
    }
    sites.forEach(function (domain) {
      var link = document.createElement('a');
      link.className = 'chip';
      link.href = 'https://' + domain;
      link.target = '_blank';
      link.rel = 'noopener';
      link.textContent = domain;
      box.appendChild(link);
    });
  }

  var defaults = DATA.allowedSites || [];
  renderSites(defaults);
  try {
    chrome.storage.local.get({ allowedSites: defaults }, function (stored) {
      void chrome.runtime.lastError;
      renderSites((stored && stored.allowedSites) || defaults);
    });
  } catch (e) { /* storage can be unavailable on a plain page preview */ }
})();
