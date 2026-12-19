/* Safe Learners Browser Guard - shared policy engine (service worker, content scripts, extension pages). */
(function (root) {
  'use strict';

  var DATA = root.SL_POLICY_DATA;
  if (!DATA) {
    throw new Error('SL_POLICY_DATA is missing. Load policy/policy-data.js first.');
  }

  var DOMAIN_RE = /^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$/;
  var CATEGORY_ORDER = ['adult', 'social', 'video', 'ads'];
  var regexCache = {};

  function normalizeText(value) {
    return String(value || '')
      .toLowerCase()
      .replace(/[\u2018\u2019']/g, '')
      .replace(/[^a-z0-9]+/g, ' ')
      .trim()
      .replace(/\s+/g, ' ');
  }

  function normalizeDomain(raw) {
    var value = String(raw || '').trim().toLowerCase();
    if (!value) return '';
    value = value.replace(/^[a-z][a-z0-9+.-]*:\/\//, '');
    value = value.split('/')[0].split('?')[0].split('#')[0].split(':')[0];
    if (value.indexOf('www.') === 0) value = value.slice(4);
    value = value.replace(/\.+$/, '');
    if (!value || value.length > 253 || !DOMAIN_RE.test(value)) return '';
    return value;
  }

  function normalizeDomainList(input) {
    var items = Array.isArray(input) ? input : String(input || '').split(/[\s,;]+/);
    var domains = [];
    var invalid = [];
    var seen = {};
    for (var i = 0; i < items.length; i++) {
      var raw = String(items[i] || '').trim();
      if (!raw) continue;
      var domain = normalizeDomain(raw);
      if (!domain) {
        invalid.push(raw.slice(0, 80));
        continue;
      }
      if (!seen[domain]) {
        seen[domain] = true;
        domains.push(domain);
      }
    }
    return { domains: domains, invalid: invalid };
  }

  function parseUrl(url) {
    try { return new URL(url); } catch (e) { return null; }
  }

  function hostOf(url) {
    var parsed = parseUrl(url);
    return parsed ? parsed.hostname.toLowerCase().replace(/\.+$/, '') : '';
  }

  function hostMatches(host, domain) {
    host = String(host || '').toLowerCase().replace(/\.+$/, '');
    domain = String(domain || '').toLowerCase().replace(/\.+$/, '');
    if (!host || !domain) return false;
    return host === domain || host.slice(-(domain.length + 1)) === '.' + domain;
  }

  function hostInList(host, domains) {
    if (!domains) return false;
    for (var i = 0; i < domains.length; i++) {
      if (hostMatches(host, domains[i])) return true;
    }
    return false;
  }

  function isProtectedYouTubeHost(host) {
    var protectedDomains = (DATA.youtube && DATA.youtube.protectedDomains) || [];
    return hostInList(host, protectedDomains);
  }

  function isYouTubeSiteHost(host) {
    return hostMatches(host, 'youtube.com') || hostMatches(host, 'youtu.be') || hostMatches(host, 'yt.be');
  }

  function textHasTerm(normalized, term) {
    term = String(term || '');
    if (!term) return false;
    var padded = ' ' + normalized + ' ';
    if (term.charAt(term.length - 1) === '*') {
      var prefix = term.slice(0, -1);
      if (prefix.indexOf(' ') !== -1) return padded.indexOf(' ' + prefix) !== -1;
      var tokens = normalized ? normalized.split(' ') : [];
      for (var i = 0; i < tokens.length; i++) {
        if (tokens[i].indexOf(prefix) === 0) return true;
      }
      return false;
    }
    return padded.indexOf(' ' + term + ' ') !== -1;
  }

  function findTerm(normalized, terms) {
    var list = terms || [];
    for (var i = 0; i < list.length; i++) {
      if (textHasTerm(normalized, list[i])) return list[i];
    }
    return null;
  }

  function findDistinctTerms(normalized, terms, minCount) {
    var list = terms || [];
    var found = [];
    for (var i = 0; i < list.length && found.length < minCount; i++) {
      if (textHasTerm(normalized, list[i])) found.push(list[i]);
    }
    return found.length >= minCount ? found : [];
  }

  function categoryRegexes(categoryKey) {
    if (regexCache[categoryKey]) return regexCache[categoryKey];
    var cat = (DATA.categories || {})[categoryKey] || {};
    var compiled = [];
    var raw = cat.urlRegexes || [];
    for (var i = 0; i < raw.length; i++) {
      try { compiled.push(new RegExp(raw[i], 'i')); } catch (e) { /* ignore invalid regex */ }
    }
    regexCache[categoryKey] = compiled;
    return compiled;
  }

  function matchesCategoryUrl(url, categoryKey) {
    var regexes = categoryRegexes(categoryKey);
    if (!regexes.length) return false;
    var variants = [url];
    try {
      var decoded = decodeURIComponent(url);
      if (decoded !== url) variants.push(decoded);
    } catch (e) { /* malformed encoding */ }
    for (var v = 0; v < variants.length; v++) {
      for (var i = 0; i < regexes.length; i++) {
        if (regexes[i].test(variants[v])) return true;
      }
    }
    return false;
  }

  function classifyUrl(url, allowedSites) {
    var parsed = parseUrl(url);
    if (!parsed) return { action: 'allow', category: null };
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
      return { action: 'allow', category: null };
    }
    var host = parsed.hostname.toLowerCase().replace(/\.+$/, '');
    if (Array.isArray(allowedSites) && allowedSites.length && hostInList(host, allowedSites)) {
      return { action: 'allow', category: 'approved_site' };
    }
    var categories = DATA.categories || {};
    for (var i = 0; i < CATEGORY_ORDER.length; i++) {
      var key = CATEGORY_ORDER[i];
      var cat = categories[key];
      if (!cat) continue;
      if (hostInList(host, cat.domains || []) || matchesCategoryUrl(url, key)) {
        return { action: 'block', category: key };
      }
    }
    return { action: 'allow', category: null };
  }

  function classifyYouTubeQuery(query) {
    var normalized = normalizeText(query);
    if (!normalized) return { allowed: false, reason: 'empty' };
    var policy = DATA.youtubePolicy || {};
    var blocked = findTerm(normalized, policy.alwaysBlockedTerms || []);
    if (blocked) return { allowed: false, reason: 'blocked_term', term: blocked };
    if (findTerm(normalized, policy.educationalChannels || [])) {
      return { allowed: true, reason: 'educational_channel' };
    }
    var edu = findTerm(normalized, policy.educationalTerms || []);
    if (edu) return { allowed: true, reason: 'educational_term', term: edu };
    return { allowed: false, reason: 'not_educational' };
  }

  function classifyYouTubeVideo(info) {
    info = info || {};
    var policy = DATA.youtubePolicy || {};
    var titleChannel = normalizeText([info.title || '', info.channel || ''].join(' '));
    if (!titleChannel) return { allowed: false, reason: 'no_metadata' };

    var blocked = findTerm(titleChannel, policy.alwaysBlockedTerms || []);
    if (blocked) return { allowed: false, reason: 'blocked_term', term: blocked };

    var channelNorm = normalizeText(info.channel || '');
    if (findTerm(channelNorm, policy.educationalChannels || [])) {
      return { allowed: true, reason: 'educational_channel' };
    }

    var edu = findTerm(titleChannel, policy.educationalTerms || []);
    if (edu) return { allowed: true, reason: 'educational_term', term: edu };

    var channelEdu = findTerm(channelNorm, policy.educationalTerms || []);
    if (channelEdu) return { allowed: true, reason: 'educational_channel_term', term: channelEdu };

    var descriptionNorm = normalizeText(info.description || '');
    if (descriptionNorm) {
      var descFound = findDistinctTerms(descriptionNorm, policy.educationalTerms || [], 2);
      if (descFound.length >= 2) {
        return { allowed: true, reason: 'educational_description', term: descFound[0] };
      }
    }
    return { allowed: false, reason: 'not_educational' };
  }

  function classifyYouTubePath(pathname) {
    var lower = String(pathname || '/').toLowerCase();
    if (lower === '' || lower === '/') return { action: 'study_search', reason: 'home' };
    if (lower === '/shorts' || lower.indexOf('/shorts/') === 0) return { action: 'block', reason: 'shorts' };
    if (
      lower === '/feed' || lower.indexOf('/feed/') === 0 ||
      lower === '/gaming' || lower.indexOf('/gaming/') === 0 ||
      lower === '/playables' || lower.indexOf('/playables/') === 0 ||
      lower === '/premium' || lower === '/hashtag' || lower.indexOf('/hashtag/') === 0
    ) {
      return { action: 'block', reason: 'feed' };
    }
    if (lower === '/results') return { action: 'check_search', reason: 'search' };
    if (lower === '/watch' || lower.indexOf('/live/') === 0) return { action: 'check_video', reason: 'video' };
    if (lower === '/playlist') return { action: 'check_playlist', reason: 'playlist' };
    return { action: 'allow', reason: 'page' };
  }

  function buildYouTubeSearchUrl(query) {
    return 'https://www.youtube.com/results?search_query=' + encodeURIComponent(String(query || '').trim());
  }

  root.SLPolicyEngine = {
    data: DATA,
    normalizeText: normalizeText,
    normalizeDomain: normalizeDomain,
    normalizeDomainList: normalizeDomainList,
    hostOf: hostOf,
    hostMatches: hostMatches,
    hostInList: hostInList,
    isProtectedYouTubeHost: isProtectedYouTubeHost,
    isYouTubeSiteHost: isYouTubeSiteHost,
    classifyUrl: classifyUrl,
    classifyYouTubeQuery: classifyYouTubeQuery,
    classifyYouTubeVideo: classifyYouTubeVideo,
    classifyYouTubePath: classifyYouTubePath,
    buildYouTubeSearchUrl: buildYouTubeSearchUrl
  };
})(typeof self !== 'undefined' ? self : this);
