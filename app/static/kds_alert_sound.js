/**
 * نغمات تنبيه KDS — Web Audio للنغمات المدمجة + HTMLAudio للملف المرفوع.
 * window.KdsAlertSound.play(profile, volumePercent, customUrl?)
 */
(function (global) {
  "use strict";

  var ctx = null;
  var unlocked = false;
  var customAudioEl = null;
  var lastError = "";

  var PROFILES = {
    beep: { label: "نغمة قصيرة (افتراضي)" },
    chime: { label: "جرس لطيف" },
    bell: { label: "جرس مطبخ" },
    kitchen: { label: "ثلاث نغمات" },
    alert: { label: "تنبيه قوي" },
    custom: { label: "ملف صوتي مرفوع (خارجي)" },
  };

  function normVolume(pct) {
    var v = Number(pct);
    if (!isFinite(v)) v = 80;
    return Math.max(0.05, Math.min(1, v / 100));
  }

  function getCtx() {
    if (ctx) return ctx;
    var Ctx = global.AudioContext || global.webkitAudioContext;
    if (!Ctx) return null;
    ctx = new Ctx();
    return ctx;
  }

  function tone(ac, freq, start, dur, vol, type) {
    var osc = ac.createOscillator();
    var gain = ac.createGain();
    osc.type = type || "sine";
    osc.frequency.value = freq;
    gain.gain.setValueAtTime(0.0001, start);
    gain.gain.exponentialRampToValueAtTime(vol, start + 0.02);
    gain.gain.exponentialRampToValueAtTime(0.0001, start + dur);
    osc.connect(gain);
    gain.connect(ac.destination);
    osc.start(start);
    osc.stop(start + dur + 0.05);
  }

  function playGenerated(profile, volumePct) {
    var ac = getCtx();
    if (!ac) return Promise.reject(new Error("no-audio"));
    if (ac.state === "suspended") {
      return ac.resume().then(function () {
        return playGenerated(profile, volumePct);
      });
    }
    var vol = normVolume(volumePct);
    var t0 = ac.currentTime;
    var p = (profile || "beep").toLowerCase();

    if (p === "chime") {
      tone(ac, 660, t0, 0.18, vol);
      tone(ac, 880, t0 + 0.14, 0.22, vol);
      tone(ac, 1100, t0 + 0.32, 0.28, vol);
    } else if (p === "bell") {
      tone(ac, 830, t0, 0.55, vol);
      tone(ac, 1245, t0, 0.45, vol * 0.35, "triangle");
    } else if (p === "kitchen") {
      tone(ac, 880, t0, 0.12, vol);
      tone(ac, 880, t0 + 0.2, 0.12, vol);
      tone(ac, 1100, t0 + 0.4, 0.2, vol);
    } else if (p === "alert") {
      tone(ac, 520, t0, 0.15, vol, "square");
      tone(ac, 780, t0 + 0.18, 0.15, vol, "square");
      tone(ac, 520, t0 + 0.36, 0.15, vol, "square");
    } else {
      tone(ac, 880, t0, 0.28, vol);
    }
    return Promise.resolve();
  }

  function resolveCustomUrl(explicit) {
    var url = (explicit || global.__KDS_CUSTOM_SOUND_URL || "").trim();
    if (url) return url;
    var link = global.document && global.document.querySelector("a[href*='/uploads/kds_sounds/']");
    if (link && link.getAttribute("href")) return link.getAttribute("href");
    return "";
  }

  function playCustomFile(url, volumePct) {
    lastError = "";
    url = (url || "").trim();
    if (!url) {
      lastError = "لا يوجد رابط للملف الصوتي المرفوع";
      return Promise.reject(new Error(lastError));
    }
    // كسر كاش المتصفح للملف
    var playUrl = url + (url.indexOf("?") >= 0 ? "&" : "?") + "t=" + Date.now();

    try {
      if (customAudioEl) {
        try { customAudioEl.pause(); } catch (e) { /* ignore */ }
      }
      customAudioEl = new Audio();
      customAudioEl.preload = "auto";
      customAudioEl.src = playUrl;
      customAudioEl.volume = normVolume(volumePct);
      var p = customAudioEl.play();
      if (p && typeof p.then === "function") {
        return p.catch(function (err) {
          lastError = (err && err.message) ? err.message : "تعذّر تشغيل الملف";
          return Promise.reject(err);
        });
      }
      return Promise.resolve();
    } catch (e) {
      lastError = (e && e.message) ? e.message : "تعذّر تشغيل الملف";
      return Promise.reject(e);
    }
  }

  function playProfile(profile, volumePct, customUrl) {
    var p = (profile || "beep").toLowerCase();
    if (p === "custom") {
      return playCustomFile(resolveCustomUrl(customUrl), volumePct);
    }
    return playGenerated(p, volumePct);
  }

  function unlock() {
    var ac = getCtx();
    var tasks = [];
    if (ac) {
      tasks.push(
        ac.resume().then(function () {
          unlocked = ac.state === "running";
          return unlocked;
        }).catch(function () {
          return false;
        })
      );
    }
    // تهيئة عنصر الصوت بعد إيماءة المستخدم (مهم لكروم)
    var url = resolveCustomUrl("");
    if (url) {
      try {
        if (!customAudioEl) customAudioEl = new Audio();
        customAudioEl.src = url;
        customAudioEl.load();
        var silent = customAudioEl.play();
        if (silent && typeof silent.then === "function") {
          tasks.push(
            silent.then(function () {
              try { customAudioEl.pause(); customAudioEl.currentTime = 0; } catch (e) { /* ignore */ }
              return true;
            }).catch(function () { return false; })
          );
        }
      } catch (e) { /* ignore */ }
    }
    if (!tasks.length) return Promise.resolve(false);
    return Promise.all(tasks).then(function (vals) {
      return vals.some(Boolean);
    });
  }

  function isUnlocked() {
    return unlocked && ctx && ctx.state === "running";
  }

  global.KdsAlertSound = {
    profiles: PROFILES,
    profileKeys: Object.keys(PROFILES),
    play: playProfile,
    unlock: unlock,
    isUnlocked: isUnlocked,
    normVolume: normVolume,
    getLastError: function () { return lastError; },
  };
})(typeof window !== "undefined" ? window : this);
