/**
 * Arena2API - Injector (MAIN world)
 * 
 * 在页面主世界中运行，可以直接访问：
 * - window.grecaptcha.enterprise
 * - window.__next_f (Next.js 数据)
 * - 页面的所有全局变量
 * 
 * 通过 window.postMessage 与 content.js 通信
 */
(function() {
  'use strict';

  var FALLBACK_SITEKEY = '6LeTGMcsAAAAALuIlkVwIxaAuZA8VledA6d3Nnb0';
  var V2_SITEKEY = '6Le3_cYsAAAAAGwWOK2RLDgNI15Bh8C0yLBOL1yL';
  var TAG = '[Arena2API]';
  var v2Promise = null;

  function extractJsonArray(text, key) {
    var keyIndex = text.indexOf('"' + key + '"');
    if (keyIndex < 0) return null;

    var start = text.indexOf('[', keyIndex + key.length + 2);
    if (start < 0) return null;

    var depth = 0;
    var inString = false;
    var escaped = false;
    for (var i = start; i < text.length; i++) {
      var ch = text[i];
      if (inString) {
        if (escaped) {
          escaped = false;
        } else if (ch === '\\') {
          escaped = true;
        } else if (ch === '"') {
          inString = false;
        }
        continue;
      }

      if (ch === '"') {
        inString = true;
      } else if (ch === '[') {
        depth++;
      } else if (ch === ']') {
        depth--;
        if (depth === 0) {
          try {
            return JSON.parse(text.substring(start, i + 1));
          } catch(e) {
            return null;
          }
        }
      }
    }
    return null;
  }

  function extractModelsFromFlightText(text) {
    if (!text || text.indexOf('initialModels') < 0) return null;
    return extractJsonArray(text, 'initialModels');
  }

  function decodeNextFlightScript(text) {
    var marker = 'self.__next_f.push(';
    var start = text.indexOf(marker);
    var end = text.lastIndexOf(')');
    if (start < 0 || end <= start) return null;

    try {
      var entry = JSON.parse(text.substring(start + marker.length, end));
      if (!Array.isArray(entry)) return null;
      for (var i = 0; i < entry.length; i++) {
        if (typeof entry[i] === 'string') {
          var models = extractModelsFromFlightText(entry[i]);
          if (models) return models;
        }
      }
    } catch(e) {}
    return null;
  }

  // ========== 提取模型列表 ==========
  function extractModels() {
    try {
      // 方法1：从 __NEXT_DATA__ 提取
      if (window.__NEXT_DATA__) {
        var props = window.__NEXT_DATA__.props;
        if (props && props.pageProps && props.pageProps.initialModels) {
          return props.pageProps.initialModels;
        }
      }

      // 方法2：从 self.__next_f 提取
      if (window.__next_f) {
        for (var i = 0; i < window.__next_f.length; i++) {
          var entry = window.__next_f[i];
          if (!entry) continue;
          for (var j = 0; j < entry.length; j++) {
            if (typeof entry[j] === 'string') {
              var flightModels = extractModelsFromFlightText(entry[j]);
              if (flightModels) return flightModels;
            }
          }
        }
      }

      // 方法3：从 HTML script 标签提取
      var scripts = document.querySelectorAll('script');
      for (var k = 0; k < scripts.length; k++) {
        var text = scripts[k].textContent || '';
        if (text.indexOf('initialModels') >= 0 && text.indexOf('self.__next_f.push') >= 0) {
          var scriptModels = decodeNextFlightScript(text);
          if (scriptModels) return scriptModels;
        }
      }
    } catch(e) {
      console.error(TAG, 'extractModels error:', e);
    }
    return null;
  }

  // ========== 提取 Next.js server action hashes ==========
  function extractNextActions() {
    // 这些 hash 用于 Next.js server actions（如 generateUploadUrl 等）
    // 暂时不需要，后续如果支持图片上传再添加
    return {};
  }

  function getRecaptchaSiteKey() {
    var scripts = document.querySelectorAll('script[src*="recaptcha/enterprise.js"]');
    for (var i = 0; i < scripts.length; i++) {
      try {
        var render = new URL(scripts[i].src, window.location.href).searchParams.get('render');
        if (render && render !== 'explicit') return render;
      } catch(e) {}
    }
    return FALLBACK_SITEKEY;
  }

  // ========== reCAPTCHA token 获取 ==========
  function getRecaptchaToken(action) {
    return new Promise(function(resolve, reject) {
      var g = window.grecaptcha && window.grecaptcha.enterprise
        ? window.grecaptcha.enterprise
        : window.grecaptcha;

      if (!g || typeof g.execute !== 'function') {
        reject(new Error('grecaptcha not available'));
        return;
      }

      g.ready(function() {
        g.execute(getRecaptchaSiteKey(), { action: action || 'chat_submit' })
          .then(resolve)
          .catch(reject);
      });
    });
  }

  function getRecaptchaV2Token() {
    if (v2Promise) return v2Promise;

    v2Promise = new Promise(function(resolve, reject) {
      var g = window.grecaptcha && window.grecaptcha.enterprise;
      if (!g || typeof g.ready !== 'function' || typeof g.render !== 'function') {
        reject(new Error('reCAPTCHA Enterprise V2 not available'));
        return;
      }

      var existing = document.getElementById('arena2api-v2-overlay');
      if (existing) existing.remove();

      var overlay = document.createElement('div');
      overlay.id = 'arena2api-v2-overlay';
      overlay.style.cssText = [
        'position:fixed',
        'inset:0',
        'z-index:2147483647',
        'display:flex',
        'align-items:center',
        'justify-content:center',
        'background:rgba(0,0,0,.72)',
        'font-family:Arial,sans-serif',
      ].join(';');

      var panel = document.createElement('div');
      panel.style.cssText = [
        'width:360px',
        'padding:24px',
        'border-radius:14px',
        'background:#111827',
        'color:#f9fafb',
        'box-shadow:0 20px 60px rgba(0,0,0,.45)',
        'text-align:center',
      ].join(';');

      var title = document.createElement('div');
      title.textContent = 'Arena verification required';
      title.style.cssText = 'font-size:18px;font-weight:700;margin-bottom:8px';

      var help = document.createElement('div');
      help.textContent = 'Complete the reCAPTCHA below. The waiting API request will retry automatically.';
      help.style.cssText = 'font-size:13px;line-height:1.5;color:#cbd5e1;margin-bottom:18px';

      var container = document.createElement('div');
      container.style.cssText = 'display:flex;justify-content:center;min-height:78px';

      panel.appendChild(title);
      panel.appendChild(help);
      panel.appendChild(container);
      overlay.appendChild(panel);
      document.documentElement.appendChild(overlay);

      var done = false;
      var timer = setTimeout(function() {
        if (done) return;
        done = true;
        overlay.remove();
        reject(new Error('reCAPTCHA V2 timed out'));
      }, 90000);

      function finish(error, token) {
        if (done) return;
        done = true;
        clearTimeout(timer);
        setTimeout(function() { overlay.remove(); }, 300);
        if (error) reject(error);
        else resolve(token);
      }

      g.ready(function() {
        try {
          g.render(container, {
            sitekey: V2_SITEKEY,
            callback: function(token) {
              finish(null, token);
            },
            'error-callback': function() {
              finish(new Error('reCAPTCHA V2 failed'));
            },
            'expired-callback': function() {
              finish(new Error('reCAPTCHA V2 expired'));
            },
            theme: document.documentElement.classList.contains('dark') ? 'dark' : 'light',
          });
        } catch(e) {
          finish(e);
        }
      });
    });

    v2Promise.then(function() {
      v2Promise = null;
    }, function() {
      v2Promise = null;
    });
    return v2Promise;
  }

  // ========== 提取 cookies ==========
  function extractCookies() {
    var cookies = {};
    try {
      var cookieStr = document.cookie;
      if (cookieStr) {
        cookieStr.split(';').forEach(function(pair) {
          var parts = pair.trim().split('=');
          if (parts.length >= 2) {
            cookies[parts[0]] = parts.slice(1).join('=');
          }
        });
      }
    } catch(e) {
      console.error(TAG, 'extractCookies error:', e);
    }
    return cookies;
  }

  // ========== 消息处理 ==========
  window.addEventListener('message', function(event) {
    if (event.source !== window) return;
    if (!event.data || event.data.from !== 'arena2api-content') return;

    var msg = event.data;
    var rid = msg.rid;

    switch (msg.type) {
      case 'GET_TOKEN':
        getRecaptchaToken(msg.action).then(function(token) {
          window.postMessage({
            from: 'arena2api-injector',
            type: 'TOKEN_OK',
            rid: rid,
            token: token,
            action: msg.action || 'chat_submit',
          }, '*');
        }).catch(function(err) {
          window.postMessage({
            from: 'arena2api-injector',
            type: 'TOKEN_ERR',
            rid: rid,
            error: err.message || String(err),
          }, '*');
        });
        break;

      case 'GET_V2_TOKEN':
        getRecaptchaV2Token().then(function(token) {
          window.postMessage({
            from: 'arena2api-injector',
            type: 'V2_TOKEN_OK',
            rid: rid,
            token: token,
          }, '*');
        }).catch(function(err) {
          window.postMessage({
            from: 'arena2api-injector',
            type: 'V2_TOKEN_ERR',
            rid: rid,
            error: err.message || String(err),
          }, '*');
        });
        break;

      case 'GET_MODELS':
        var models = extractModels();
        window.postMessage({
          from: 'arena2api-injector',
          type: 'MODELS_OK',
          rid: rid,
          models: models,
        }, '*');
        break;

      case 'GET_COOKIES':
        var cookies = extractCookies();
        window.postMessage({
          from: 'arena2api-injector',
          type: 'COOKIES_OK',
          rid: rid,
          cookies: cookies,
        }, '*');
        break;

      case 'CHECK':
        var g = window.grecaptcha && window.grecaptcha.enterprise
          ? window.grecaptcha.enterprise
          : window.grecaptcha;
        window.postMessage({
          from: 'arena2api-injector',
          type: 'CHECK_OK',
          rid: rid,
          recaptcha: !!(g && typeof g.execute === 'function'),
          enterprise: !!(window.grecaptcha && window.grecaptcha.enterprise),
        }, '*');
        break;
    }
  });

  // ========== 初始化通知 ==========
  // 延迟一下确保 content.js 已经在监听
  setTimeout(function() {
    var models = extractModels();
    var cookies = extractCookies();
    window.postMessage({
      from: 'arena2api-injector',
      type: 'INIT',
      models: models,
      cookies: cookies,
    }, '*');
    console.log(TAG, 'Injector ready, models:', models ? models.length : 0, 'cookies:', Object.keys(cookies).join(', '));
  }, 1000);

})();
