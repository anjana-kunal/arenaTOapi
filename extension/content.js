/**
 * Arena2API - Content Script (ISOLATED world)
 * 
 * 消息桥梁：injector.js <-> content.js <-> background.js
 */
(function() {
  'use strict';

  var TAG = '[Arena2API]';
  var rid = 0;
  var pending = {};  // rid -> {resolve, reject, timer}

  // ========== 向 injector.js 发消息 ==========
  function callInjector(type, data) {
    var id = 'r' + (++rid) + '_' + Date.now();
    return new Promise(function(resolve, reject) {
      var timer = setTimeout(function() {
        delete pending[id];
        reject(new Error('Injector timeout'));
      }, 20000);
      pending[id] = { resolve: resolve, reject: reject, timer: timer };
      var msg = { from: 'arena2api-content', type: type, rid: id };
      if (data) {
        for (var k in data) msg[k] = data[k];
      }
      window.postMessage(msg, '*');
    });
  }

  // ========== 监听 injector.js 响应 ==========
  window.addEventListener('message', function(event) {
    if (event.source !== window) return;
    if (!event.data || event.data.from !== 'arena2api-injector') return;

    var msg = event.data;

    // 带 rid 的响应
    if (msg.rid && pending[msg.rid]) {
      var p = pending[msg.rid];
      clearTimeout(p.timer);
      delete pending[msg.rid];
      if (msg.type.endsWith('_ERR')) {
        p.reject(new Error(msg.error || 'Unknown error'));
      } else {
        p.resolve(msg);
      }
      return;
    }

    // INIT 消息（无 rid）
    if (msg.type === 'INIT') {
      console.log(TAG, 'Injector initialized, models:', msg.models ? msg.models.length : 0, 'cookies:', msg.cookies ? Object.keys(msg.cookies).join(', ') : 'none');
      // 通知 background
      chrome.runtime.sendMessage({
        type: 'PAGE_INIT',
        models: msg.models,
        pageCookies: msg.cookies,
      });
      // 开始持续 token 刷新
      setTimeout(function() {
        fetchAndPushToken();
        startTokenRefreshLoop();
      }, 2000);
    }
  });

  // ========== 获取 token 并推送给 background ==========
  var fetchInProgress = false;

  function fetchAndPushToken() {
    if (fetchInProgress) return;
    fetchInProgress = true;
    callInjector('GET_TOKEN', { action: 'chat_submit' }).then(function(result) {
      fetchInProgress = false;
      if (result.token) {
        console.log(TAG, 'Got V3 token:', result.token.length, 'chars');
        chrome.runtime.sendMessage({
          type: 'NEW_TOKEN',
          token: result.token,
          action: result.action || 'chat_submit',
        });
      }
    }).catch(function(err) {
      fetchInProgress = false;
      console.warn(TAG, 'Token error:', err.message);
    });
  }

  // ========== Continuous token refresh loop ==========
  // Keeps the token pool topped up so Arena never asks for v2 captcha
  var refreshLoopStarted = false;

  function startTokenRefreshLoop() {
    if (refreshLoopStarted) return;
    refreshLoopStarted = true;
    console.log(TAG, 'Starting continuous token refresh loop (every 25s)');

    setInterval(function() {
      fetchAndPushToken();
    }, 25000);  // Every 25 seconds (tokens expire in ~120s, this keeps pool full)
  }

  // ========== 监听 background 请求 ==========
  chrome.runtime.onMessage.addListener(function(msg, sender, sendResponse) {
    if (msg.type === 'NEED_TOKEN') {
      callInjector('GET_TOKEN', { action: msg.action || 'chat_submit' }).then(function(result) {
        sendResponse({ token: result.token, action: result.action });
      }).catch(function(err) {
        sendResponse({ error: err.message });
      });
      return true;
    }

    if (msg.type === 'NEED_V2_TOKEN') {
      callInjector('GET_V2_TOKEN').then(function(result) {
        sendResponse({ token: result.token });
      }).catch(function(err) {
        sendResponse({ error: err.message });
      });
      return true;
    }

    if (msg.type === 'NEED_MODELS') {
      callInjector('GET_MODELS').then(function(result) {
        sendResponse({ models: result.models });
      }).catch(function(err) {
        sendResponse({ error: err.message });
      });
      return true;
    }

    if (msg.type === 'NEED_COOKIES') {
      callInjector('GET_COOKIES').then(function(result) {
        sendResponse({ cookies: result.cookies });
      }).catch(function(err) {
        sendResponse({ error: err.message });
      });
      return true;
    }

    if (msg.type === 'CHECK_PAGE') {
      callInjector('CHECK').then(function(result) {
        sendResponse(result);
      }).catch(function(err) {
        sendResponse({ error: err.message });
      });
      return true;
    }
  });

  // ========== 初始化 ==========
  console.log(TAG, 'Content script loaded');
  chrome.runtime.sendMessage({ type: 'TAB_READY' });

  // Check for reCAPTCHA availability and start fetching immediately
  // NO 60-second limit — keep checking until reCAPTCHA is ready
  var checkCount = 0;
  var checker = setInterval(function() {
    checkCount++;
    callInjector('CHECK').then(function(result) {
      if (result.recaptcha) {
        clearInterval(checker);
        console.log(TAG, 'reCAPTCHA ready, starting token fetch');
        fetchAndPushToken();
        startTokenRefreshLoop();
      }
    }).catch(function() {});
  }, 2000);

})();
