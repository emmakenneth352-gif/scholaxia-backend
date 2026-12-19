/* Safe Learners Browser Guard - YouTube educational-only guard (runs at document_start). */
(function () {
  'use strict';

  if (window.top !== window) return;
  var E = window.SLPolicyEngine;
  if (!E) return;

  var BLOCKED_PAGE = chrome.runtime.getURL('blocked/youtube.html');
  var STUDY_SEARCH_PAGE = chrome.runtime.getURL('youtube-study.html');
  var lastHref = '';
  var checkToken = 0;
  var overlay = null;
  var filterTimer = null;
  var weMutedAd = false;

  function report(detail) {
    try {
      chrome.runtime.sendMessage({ type: 'sl:reportBlocked', category: 'youtube', detail: detail || {} }, function () {
        void chrome.runtime.lastError;
      });
    } catch (e) { /* extension context can be invalidated on reload */ }
  }

  function stopLoading() {
    try { window.stop(); } catch (e) { /* ignore */ }
  }

  function removeOverlay() {
    if (overlay && overlay.parentNode) overlay.parentNode.removeChild(overlay);
    overlay = null;
  }

  function ensureOverlay() {
    if (overlay && overlay.parentNode) return overlay;
    if (!document.documentElement) return null;
    overlay = document.createElement('div');
    overlay.id = 'sl-youtube-checking';
    overlay.setAttribute('role', 'status');
    overlay.textContent = 'Safe Learners is checking this YouTube page for educational content…';
    overlay.setAttribute('style', [
      'position:fixed', 'inset:0', 'z-index:2147483647', 'background:#0B3D2E', 'color:#FFFFFF',
      'display:flex', 'align-items:center', 'justify-content:center', 'text-align:center',
      'padding:24px', 'font:600 16px/1.5 "Segoe UI",system-ui,sans-serif'
    ].join(';'));
    document.documentElement.appendChild(overlay);
    return overlay;
  }

  function goBlocked(reason, extra) {
    stopLoading();
    removeOverlay();
    extra = extra || {};
    var hash = '#reason=' + encodeURIComponent(reason || 'not_educational') + '&src=guard';
    if (extra.query) hash += '&q=' + encodeURIComponent(String(extra.query).slice(0, 180));
    if (extra.title) hash += '&title=' + encodeURIComponent(String(extra.title).slice(0, 180));
    report({
      reason: reason || 'not_educational',
      query: extra.query ? String(extra.query).slice(0, 180) : '',
      title: extra.title ? String(extra.title).slice(0, 180) : '',
      url: String(location.href).slice(0, 500)
    });
    location.replace(BLOCKED_PAGE + hash);
  }

  function goStudySearch(reason) {
    stopLoading();
    removeOverlay();
    report({ reason: reason || 'home', url: String(location.href).slice(0, 500) });
    location.replace(STUDY_SEARCH_PAGE + '#reason=' + encodeURIComponent(reason || 'home'));
  }

  function firstText(selectors) {
    for (var i = 0; i < selectors.length; i++) {
      var el = document.querySelector(selectors[i]);
      if (!el) continue;
      var value = (el.getAttribute && el.getAttribute('content')) || el.textContent || '';
      value = String(value).replace(/\s+/g, ' ').trim();
      if (value) return value;
    }
    return '';
  }

  function cleanDocTitle() {
    var title = String(document.title || '').replace(/\s*-\s*YouTube\s*$/i, '').trim();
    if (!title || title.toLowerCase() === 'youtube') return '';
    return title;
  }

  function getVideoMeta() {
    var title = firstText([
      'h1.ytd-watch-metadata yt-formatted-string',
      'ytd-watch-metadata h1',
      'h1.title yt-formatted-string',
      '#title h1',
      'meta[name="title"]'
    ]) || cleanDocTitle();
    var channel = firstText([
      'ytd-video-owner-renderer ytd-channel-name #text a',
      'ytd-video-owner-renderer ytd-channel-name #text',
      'ytd-channel-name #text',
      '#owner #channel-name a',
      '#channel-name a'
    ]);
    var description = firstText([
      '#description-inline-expander',
      '#description yt-formatted-string',
      'meta[name="description"]',
      'meta[itemprop="description"]'
    ]).slice(0, 800);
    var keywords = firstText(['meta[name="keywords"]']).slice(0, 300);
    return { title: title.slice(0, 220), channel: channel.slice(0, 140), description: description, keywords: keywords };
  }

  function getPlaylistMeta() {
    var title = firstText([
      'ytd-playlist-header-renderer h1 yt-formatted-string',
      'ytd-playlist-header-renderer h1',
      'ytd-playlist-panel-renderer #title',
      '#page-manager h1',
      'meta[name="title"]'
    ]) || cleanDocTitle();
    var channel = firstText([
      'ytd-playlist-header-renderer ytd-channel-name #text',
      'ytd-playlist-header-renderer #channel-name a',
      'ytd-video-owner-renderer ytd-channel-name #text'
    ]);
    var description = firstText([
      'ytd-playlist-header-renderer #description',
      'meta[name="description"]'
    ]).slice(0, 800);
    return { title: title.slice(0, 220), channel: channel.slice(0, 140), description: description, keywords: '' };
  }

  function checkMetadataPage(token, kind) {
    ensureOverlay();
    var started = Date.now();
    var lastSignature = '';
    var stableSince = Date.now();

    function finishIfAllowed(meta) {
      var result = E.classifyYouTubeVideo(meta);
      if (result.allowed) {
        removeOverlay();
        return true;
      }
      return false;
    }

    function tick() {
      if (token !== checkToken) return;
      var meta = kind === 'playlist' ? getPlaylistMeta() : getVideoMeta();
      var signature = (meta.title + '|' + meta.channel).toLowerCase();
      if (signature !== lastSignature) {
        lastSignature = signature;
        stableSince = Date.now();
      }
      var elapsed = Date.now() - started;
      var stableMs = Date.now() - stableSince;

      if (meta.title && elapsed >= 150 && finishIfAllowed(meta)) return;

      if (meta.title && stableMs >= 320) {
        var hasMore = !!(meta.channel || meta.description);
        if (hasMore || elapsed > 1400) {
          var result = E.classifyYouTubeVideo(meta);
          if (result.allowed) {
            removeOverlay();
            return;
          }
          if (hasMore || elapsed > 1400) {
            goBlocked(kind === 'playlist' ? 'non_educational_playlist' : 'non_educational_video', { title: meta.title });
            return;
          }
        }
      }

      if (elapsed > 6000) {
        var finalMeta = kind === 'playlist' ? getPlaylistMeta() : getVideoMeta();
        if (finalMeta.title && finishIfAllowed(finalMeta)) return;
        goBlocked(kind === 'playlist' ? 'non_educational_playlist' : 'non_educational_video', { title: finalMeta.title || '' });
        return;
      }

      setTimeout(tick, 140);
    }

    setTimeout(tick, 80);
  }

  function checkResultsPage(token) {
    var params = new URLSearchParams(location.search);
    var query = params.get('search_query') || '';
    if (!query.trim()) {
      goStudySearch('search_home');
      return;
    }
    var result = E.classifyYouTubeQuery(query);
    if (!result.allowed) {
      goBlocked('non_educational_search', { query: query });
      return;
    }
    removeOverlay();
    if (token === checkToken) scheduleFilter();
  }

  function setHidden(el, hide) {
    if (hide) el.style.setProperty('display', 'none', 'important');
    else el.style.removeProperty('display');
  }

  function filterVideoItems() {
    if (location.pathname !== '/results' && location.pathname !== '/watch' && location.pathname !== '/playlist') {
      return;
    }
    var selector = [
      'ytd-video-renderer', 'ytd-grid-video-renderer', 'ytd-compact-video-renderer',
      'ytd-playlist-video-renderer', 'ytd-rich-item-renderer'
    ].join(',');
    var items = document.querySelectorAll(selector);
    for (var i = 0; i < items.length; i++) {
      var item = items[i];
      if (item.querySelector('a[href^="/shorts/"]') && !item.querySelector('#video-title, #video-title-link')) {
        setHidden(item, true);
        continue;
      }
      var titleEl = item.querySelector('#video-title-link, #video-title, h3 a, a#video-title-link');
      if (!titleEl) continue;
      var title = String(titleEl.getAttribute('title') || titleEl.textContent || '').replace(/\s+/g, ' ').trim();
      if (!title || title.length < 3) continue;
      var channelEl = item.querySelector('ytd-channel-name #text, ytd-channel-name a, #channel-name a, #channel-name #text, ytd-channel-name');
      var channel = channelEl ? String(channelEl.textContent || '').replace(/\s+/g, ' ').trim() : '';
      var signature = (title + '|' + channel).slice(0, 400);
      if (item.getAttribute('data-sl-checked') === signature) continue;
      item.setAttribute('data-sl-checked', signature);
      var result = E.classifyYouTubeVideo({ title: title, channel: channel, description: '', keywords: '' });
      setHidden(item, !result.allowed);
    }

    var shortsShelves = document.querySelectorAll(
      'ytd-reel-shelf-renderer, ytd-rich-shelf-renderer[is-shorts], ytm-reel-shelf-renderer, ' +
      'ytd-reel-item-renderer, ytd-rich-item-renderer:has(a[href^="/shorts/"]), ' +
      'ytd-video-renderer:has(a[href^="/shorts/"])'
    );
    for (var s = 0; s < shortsShelves.length; s++) setHidden(shortsShelves[s], true);
  }

  function scheduleFilter() {
    if (filterTimer) return;
    filterTimer = setTimeout(function () {
      filterTimer = null;
      try { filterVideoItems(); } catch (e) { /* ignore DOM races */ }
    }, 180);
  }

  function handleAds() {
    var player = document.querySelector('.html5-video-player');
    if (!player) return;
    var adShowing = player.classList.contains('ad-showing') || player.classList.contains('ad-interrupting');
    var video = player.querySelector('video');
    if (adShowing) {
      var skip = player.querySelector(
        '.ytp-ad-skip-button, .ytp-ad-skip-button-modern, .ytp-skip-ad-button, ' +
        '.ytp-ad-survey-answer-button, .ytp-ad-overlay-close-button'
      );
      if (skip) {
        try { skip.click(); } catch (e) { /* ignore */ }
      }
      if (video) {
        if (!video.muted) {
          video.muted = true;
          weMutedAd = true;
        }
        if (isFinite(video.duration) && video.duration > 0) {
          try { video.currentTime = video.duration; } catch (e) { /* ignore */ }
        }
      }
      var close = player.querySelector('.ytp-ad-overlay-close-button, .ytp-ad-overlay-close-container');
      if (close) {
        try { close.click(); } catch (e) { /* ignore */ }
      }
    } else if (weMutedAd && video) {
      video.muted = false;
      weMutedAd = false;
    }
  }

  function evaluateUrl() {
    var token = ++checkToken;
    removeOverlay();
    var parsed;
    try { parsed = new URL(location.href); } catch (e) { return; }
    var host = parsed.hostname.toLowerCase();
    if (host === 'music.youtube.com') {
      goBlocked('youtube_music', {});
      return;
    }
    if (!(host === 'youtube.com' || E.hostMatches(host, 'youtube.com'))) return;

    var type = E.classifyYouTubePath(parsed.pathname);
    if (type.action === 'study_search') {
      goStudySearch(type.reason);
      return;
    }
    if (type.action === 'block') {
      goBlocked(type.reason === 'shorts' ? 'shorts' : 'feed', {});
      return;
    }
    if (type.action === 'check_search') {
      checkResultsPage(token);
      return;
    }
    if (type.action === 'check_video') {
      checkMetadataPage(token, 'watch');
      return;
    }
    if (type.action === 'check_playlist') {
      checkMetadataPage(token, 'playlist');
      return;
    }
    scheduleFilter();
  }

  function onLocationMayHaveChanged() {
    if (location.href === lastHref) return;
    lastHref = location.href;
    evaluateUrl();
  }

  // Detect YouTube SPA navigation in every supported way.
  try {
    ['pushState', 'replaceState'].forEach(function (method) {
      var original = history[method];
      if (typeof original !== 'function') return;
      history[method] = function () {
        var result = original.apply(this, arguments);
        setTimeout(onLocationMayHaveChanged, 0);
        return result;
      };
    });
  } catch (e) { /* ignore */ }

  window.addEventListener('popstate', function () { setTimeout(onLocationMayHaveChanged, 0); });
  window.addEventListener('yt-navigate-finish', function () { setTimeout(onLocationMayHaveChanged, 0); });
  window.addEventListener('yt-page-data-updated', function () { setTimeout(onLocationMayHaveChanged, 0); });

  function startObserver() {
    try {
      var observer = new MutationObserver(function () {
        if (location.pathname === '/results' || location.pathname === '/watch' || location.pathname === '/playlist') {
          scheduleFilter();
        }
      });
      if (document.documentElement) {
        observer.observe(document.documentElement, { childList: true, subtree: true });
      } else {
        document.addEventListener('DOMContentLoaded', startObserver, { once: true });
      }
    } catch (e) { /* ignore */ }
  }

  startObserver();
  evaluateUrl();
  lastHref = location.href;

  setInterval(function () {
    onLocationMayHaveChanged();
    handleAds();
  }, 400);
})();
