/**
 * تنبيه صوتي لطلبات محادثة الويب — تظهر في قسم التوصيل/الاستلام.
 * حماية: مؤقت واحد، إيقاف عند إخفاء التبويب، لا تداخل طلبات، backoff بعد الفشل.
 */
(function (global) {
  "use strict";

  var knownIds = new Set();
  var initialized = false;
  var STORAGE_KEY = "pos_web_chat_known_ids";
  var pollTimer = null;
  var inFlight = false;
  var abortCtrl = null;
  var refreshAfterFlight = false;
  var BASE_MS = 20000;
  var MAX_MS = 120000;
  var backoffMs = BASE_MS;

  function loadKnownFromStorage() {
    try {
      var raw = sessionStorage.getItem(STORAGE_KEY);
      if (!raw) return;
      raw.split(",").forEach(function (p) {
        var n = parseInt(p, 10);
        if (n > 0) knownIds.add(n);
      });
    } catch (e) { /* ignore */ }
  }

  function saveKnownToStorage() {
    try {
      sessionStorage.setItem(STORAGE_KEY, Array.from(knownIds).join(","));
    } catch (e) { /* ignore */ }
  }

  function readAllSaleIds() {
    var ids = [];
    document.querySelectorAll("[data-web-chat-sale-ids]").forEach(function (el) {
      (el.getAttribute("data-web-chat-sale-ids") || "")
        .split(",")
        .forEach(function (p) {
          var n = parseInt(p, 10);
          if (n > 0) ids.push(n);
        });
    });
    return ids;
  }

  function playNewOrderSound() {
    if (global.KdsAlertSound && global.KdsAlertSound.play) {
      global.KdsAlertSound.play("kitchen", 92).catch(function () { /* ignore */ });
      setTimeout(function () {
        global.KdsAlertSound.play("chime", 85).catch(function () { /* ignore */ });
      }, 420);
    }
  }

  function syncKnownIds() {
    var ids = readAllSaleIds();
    if (!initialized) {
      loadKnownFromStorage();
      if (knownIds.size === 0) {
        ids.forEach(function (id) { knownIds.add(id); });
      } else {
        ids.forEach(function (id) {
          if (!knownIds.has(id)) knownIds.add(id);
        });
      }
      initialized = true;
      saveKnownToStorage();
      return;
    }
    var hasNew = false;
    ids.forEach(function (id) {
      if (!knownIds.has(id)) {
        knownIds.add(id);
        hasNew = true;
      }
    });
    Array.from(knownIds).forEach(function (id) {
      if (ids.indexOf(id) === -1) knownIds.delete(id);
    });
    saveKnownToStorage();
    if (hasNew) playNewOrderSound();
  }

  function unlockAudioOnce() {
    if (global.KdsAlertSound && global.KdsAlertSound.unlock) {
      global.KdsAlertSound.unlock();
    }
  }

  function railSaleCount(incomingId) {
    var root = document.getElementById(incomingId);
    if (!root) return 0;
    var holder = root.querySelector("[data-web-chat-sale-ids]");
    if (!holder) return 0;
    return (holder.getAttribute("data-web-chat-sale-ids") || "")
      .split(",")
      .map(function (p) { return parseInt(p, 10); })
      .filter(function (n) { return n > 0; }).length;
  }

  function setRailBadge(railId, count) {
    var section = document.querySelector('.pos-rail-section[data-rail-id="' + railId + '"]');
    if (!section) return;
    var title = section.querySelector(".pos-rail-section__title");
    if (!title) return;
    var badge = title.querySelector(".pos-rail-chat-badge");
    if (count > 0) {
      if (!badge) {
        badge = document.createElement("span");
        badge.className = "pos-rail-chat-badge";
        title.appendChild(document.createTextNode(" "));
        title.appendChild(badge);
      }
      badge.textContent = String(count);
    } else if (badge) {
      badge.remove();
    }
  }

  function syncRailChatBadges() {
    setRailBadge("delivery", railSaleCount("pos-chat-delivery-incoming"));
    setRailBadge("pickup", railSaleCount("pos-chat-pickup-incoming"));
  }

  function bindOpenButtons(root) {
    if (global.initPosOpenOrderLinks) global.initPosOpenOrderLinks();
    if (!root) return;
    root.querySelectorAll("[data-open-order]").forEach(function (btn) {
      if (btn._posOpenBound) return;
      btn._posOpenBound = true;
      btn.addEventListener("click", function (e) {
        e.preventDefault();
        var sid = btn.getAttribute("data-open-order");
        if (!sid) return;
        var f = document.createElement("form");
        f.method = "post";
        f.action = "/pos/open-order/" + sid;
        if (global.posEnsureCsrf) global.posEnsureCsrf(f);
        else {
          var meta = document.querySelector('meta[name="csrf-token"]');
          var tok = meta && meta.getAttribute("content");
          if (tok) {
            var inp = document.createElement("input");
            inp.type = "hidden";
            inp.name = "csrf_token";
            inp.value = tok;
            f.appendChild(inp);
          }
        }
        document.body.appendChild(f);
        f.submit();
      });
    });
  }

  function clearPollTimer() {
    if (pollTimer) {
      clearTimeout(pollTimer);
      pollTimer = null;
    }
  }

  function schedulePoll(ms) {
    clearPollTimer();
    pollTimer = setTimeout(pollChatRails, ms);
  }

  function pollChatRails() {
    if (document.hidden) {
      clearPollTimer();
      return;
    }
    if (!document.getElementById("pos-chat-delivery-incoming")) {
      schedulePoll(backoffMs);
      return;
    }
    if (inFlight) {
      refreshAfterFlight = true;
      return;
    }
    inFlight = true;
    if (abortCtrl) {
      try { abortCtrl.abort(); } catch (e) { /* ignore */ }
    }
    abortCtrl = (typeof AbortController !== "undefined") ? new AbortController() : null;
    var opts = { credentials: "same-origin", cache: "no-store" };
    if (abortCtrl) opts.signal = abortCtrl.signal;
    fetch("/pos/web-chat-rails", opts)
      .then(function (r) {
        if (!r.ok) throw new Error("bad status");
        return r.text();
      })
      .then(function (html) {
        if (!html) return;
        var wrap = document.createElement("div");
        wrap.innerHTML = html.trim();
        ["pos-chat-delivery-incoming", "pos-chat-pickup-incoming"].forEach(function (id) {
          var incoming = wrap.querySelector("#" + id);
          var target = document.getElementById(id);
          if (incoming && target) {
            target.replaceWith(incoming);
            bindOpenButtons(incoming);
          }
        });
        syncKnownIds();
        syncRailChatBadges();
        backoffMs = BASE_MS;
      })
      .catch(function (err) {
        if (err && err.name === "AbortError") return;
        backoffMs = Math.min(MAX_MS, Math.floor(backoffMs * 1.5));
      })
      .finally(function () {
        inFlight = false;
        if (refreshAfterFlight) {
          refreshAfterFlight = false;
          pollChatRails();
          return;
        }
        if (!document.hidden) schedulePoll(backoffMs);
      });
  }

  function startPoll() {
    if (pollTimer) return;
    schedulePoll(BASE_MS);
  }

  function boot() {
    bindOpenButtons(document);
    syncKnownIds();
    syncRailChatBadges();
    startPoll();
    document.body.addEventListener("click", unlockAudioOnce, { once: true });
    document.body.addEventListener("keydown", unlockAudioOnce, { once: true });
    document.addEventListener("visibilitychange", function () {
      if (document.hidden) {
        clearPollTimer();
        if (abortCtrl) {
          try { abortCtrl.abort(); } catch (e) { /* ignore */ }
        }
        inFlight = false;
      } else {
        backoffMs = BASE_MS;
        schedulePoll(500);
      }
    });
  }

  document.body.addEventListener("htmx:afterSwap", function (ev) {
    var t = ev.detail && ev.detail.target;
    if (!t) return;
    if (
      t.id === "pos-order-hub"
      || t.id === "pos-sidebar-live"
      || t.id === "pos-chat-delivery-incoming"
      || t.id === "pos-chat-pickup-incoming"
    ) {
      bindOpenButtons(t);
      syncKnownIds();
      syncRailChatBadges();
      pollChatRails();
    }
  });

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})(typeof window !== "undefined" ? window : this);
