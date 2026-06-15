/**
 * Arena2API - Popup
 */
(function() {
  var $ = function(id) { return document.getElementById(id); };

  var proxyUrl = 'http://127.0.0.1:9090';

  function showToast(msg) {
    var toast = $('toast');
    toast.textContent = msg || 'Copied!';
    toast.style.display = 'block';
    setTimeout(function() { toast.style.display = 'none'; }, 1500);
  }

  function copyToClipboard(text) {
    navigator.clipboard.writeText(text).then(function() {
      showToast('Copied to clipboard!');
    }).catch(function() {
      // Fallback
      var ta = document.createElement('textarea');
      ta.value = text;
      document.body.appendChild(ta);
      ta.select();
      document.execCommand('copy');
      document.body.removeChild(ta);
      showToast('Copied!');
    });
  }

  function update(s) {
    if (!s) return;
    // Server
    if (s.connected) {
      $('srv').innerHTML = '<span class="dot dot-g"></span>Connected';
      $('srv').className = 'val ok';
    } else {
      $('srv').innerHTML = '<span class="dot dot-r"></span>Disconnected';
      $('srv').className = 'val err';
    }
    // Tab
    if (s.tabId) {
      $('tab').innerHTML = '<span class="dot dot-g"></span>Active';
      $('tab').className = 'val ok';
    } else {
      $('tab').innerHTML = '<span class="dot dot-y"></span>No Tab';
      $('tab').className = 'val warn';
    }
    // Error
    $('err').textContent = s.lastError || 'None';
    $('err').className = 'val ' + (s.lastError ? 'err' : 'ok');
    // V3
    $('v3').textContent = s.v3Count || 0;
    $('v3').className = 'val ' + (s.v3Count > 0 ? 'ok' : 'warn');
    // Auth
    if (s.hasAuth) {
      $('auth').innerHTML = '<span class="dot dot-g"></span>Yes';
      $('auth').className = 'val ok';
    } else {
      $('auth').innerHTML = '<span class="dot dot-r"></span>No';
      $('auth').className = 'val err';
    }
    // Models
    $('mdl').textContent = s.modelCount || 0;
    $('mdl').className = 'val ' + (s.modelCount > 0 ? 'ok' : 'warn');
  }

  // ========== API Key Management ==========
  function fetchKeys() {
    var url = proxyUrl.replace(/\/+$/, '') + '/v1/api-keys';
    fetch(url)
      .then(function(r) { return r.json(); })
      .then(function(data) { renderKeys(data.keys || []); })
      .catch(function() {
        $('keyList').innerHTML = '<div style="color:#f87171; font-size:11px; padding:4px 0;">Cannot reach server</div>';
      });
  }

  function renderKeys(keys) {
    var list = $('keyList');
    if (!keys.length) {
      list.innerHTML = '<div style="color:#6b7280; font-size:11px; padding:4px 0;">No API keys. Generate one below.</div>';
      return;
    }
    var html = '';
    keys.forEach(function(k) {
      var badgeClass = k.source === 'env' ? 'env' : (k.source === 'generated' ? 'gen' : 'cust');
      var badgeText = k.source === 'env' ? 'ENV' : (k.source === 'generated' ? 'GEN' : 'CUSTOM');
      html += '<div class="key-item">';
      html += '<span class="key-badge ' + badgeClass + '">' + badgeText + '</span>';
      html += '<span class="key-val" title="Click to copy">' + k.key_masked + '</span>';
      if (k.name) html += '<span class="key-name">' + k.name + '</span>';
      html += '<div class="key-actions">';
      html += '<button class="copy-btn" data-key="' + k.key + '">Copy</button>';
      if (k.source !== 'env') {
        html += '<button class="del-btn danger" data-key="' + k.key + '">✕</button>';
      }
      html += '</div></div>';
    });
    list.innerHTML = html;

    // Attach copy handlers
    list.querySelectorAll('.copy-btn').forEach(function(btn) {
      btn.onclick = function() { copyToClipboard(btn.getAttribute('data-key')); };
    });
    // Attach delete handlers
    list.querySelectorAll('.del-btn').forEach(function(btn) {
      btn.onclick = function() { deleteKey(btn.getAttribute('data-key')); };
    });
  }

  function generateKey() {
    var name = $('keyName').value.trim();
    var url = proxyUrl.replace(/\/+$/, '') + '/v1/api-keys/generate';
    fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name: name || '' }),
    })
      .then(function(r) { return r.json(); })
      .then(function(data) {
        if (data.key) {
          copyToClipboard(data.key);
          showToast('Key generated & copied!');
          $('keyName').value = '';
          fetchKeys();
        }
      })
      .catch(function(e) { showToast('Error: ' + e.message); });
  }

  function addCustomKey() {
    var key = $('customKey').value.trim();
    var name = $('keyName').value.trim();
    if (!key) { showToast('Enter an API key'); return; }
    if (key.length < 8) { showToast('Key too short (min 8 chars)'); return; }
    var url = proxyUrl.replace(/\/+$/, '') + '/v1/api-keys/add';
    fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ key: key, name: name || 'custom' }),
    })
      .then(function(r) { return r.json(); })
      .then(function(data) {
        if (data.message) {
          showToast('Key added!');
          $('customKey').value = '';
          $('keyName').value = '';
          fetchKeys();
        } else if (data.detail) {
          showToast(data.detail);
        }
      })
      .catch(function(e) { showToast('Error: ' + e.message); });
  }

  function deleteKey(key) {
    var url = proxyUrl.replace(/\/+$/, '') + '/v1/api-keys';
    fetch(url, {
      method: 'DELETE',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ key: key }),
    })
      .then(function(r) { return r.json(); })
      .then(function() {
        showToast('Key deleted');
        fetchKeys();
      })
      .catch(function(e) { showToast('Error: ' + e.message); });
  }

  // ========== Existing handlers ==========
  function refresh() {
    chrome.runtime.sendMessage({ type: 'GET_STATUS' }, function(s) {
      if (!chrome.runtime.lastError && s) update(s);
    });
  }

  $('save').onclick = function() {
    var url = $('url').value.trim();
    if (url) {
      proxyUrl = url;
      chrome.runtime.sendMessage({ type: 'SET_PROXY_URL', url: url }, function() {
        $('save').textContent = 'OK!';
        setTimeout(function() { $('save').textContent = 'Save'; }, 1000);
        fetchKeys();
      });
    }
  };

  $('open').onclick = function() {
    chrome.tabs.create({ url: 'https://arena.ai/?mode=direct' });
    window.close();
  };

  $('token').onclick = function() {
    chrome.runtime.sendMessage({ type: 'FORCE_TOKEN' }, function() {
      $('token').textContent = 'Sent!';
      setTimeout(function() { $('token').textContent = 'Get Token'; refresh(); }, 1500);
    });
  };

  $('push').onclick = function() {
    chrome.runtime.sendMessage({ type: 'FORCE_PUSH' }, function() {
      $('push').textContent = 'OK!';
      setTimeout(function() { $('push').textContent = 'Push'; refresh(); }, 1000);
    });
  };

  $('genKey').onclick = generateKey;
  $('addKey').onclick = addCustomKey;

  // Init
  chrome.storage.local.get(['proxyUrl'], function(r) {
    proxyUrl = r.proxyUrl || 'http://127.0.0.1:9090';
    $('url').value = proxyUrl;
    fetchKeys();
  });
  refresh();
  setInterval(refresh, 2000);
})();
