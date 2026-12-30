/* iPad Web Hub viewer — plain ES5 for iOS 12.5.7 Safari.
   Incorporates TapDeck's iOS 12 keyboard-dismissal and standalone-app auth patterns. */
(function () {
  'use strict';

  var APP = window.IPD_APP || { id: 'discord', name: 'Discord', toolbar: 0 };
  var TOK_KEY = 'ipd-auth-tok';
  var stageEl = document.getElementById('stage');
  var canvas = document.getElementById('screen');
  var ctx = canvas.getContext('2d');
  var statusEl = document.getElementById('status');
  var ringEl = document.getElementById('ring');

  var dockEl = document.getElementById('dock');
  var dockOpenBtn = document.getElementById('dock-open');
  var dockCloseBtn = document.getElementById('dock-close');
  var urlForm = document.getElementById('url-form');
  var urlIn = document.getElementById('url-in');
  var btnBack = document.getElementById('btn-back');
  var btnFwd = document.getElementById('btn-fwd');
  var btnUrlToggle = document.getElementById('btn-url-toggle');
  var btnTypeToggle = document.getElementById('btn-type-toggle');
  var btnUa = document.getElementById('btn-ua');
  var typeForm = document.getElementById('type-form');
  var typeIn = document.getElementById('type-in');
  var btnInsert = document.getElementById('btn-insert');
  var btnReload = document.getElementById('btn-reload');
  var btnHome = document.getElementById('btn-home');
  var btnNative = document.getElementById('btn-native');
  var btnPin = document.getElementById('btn-pin');
  var btnHub = document.getElementById('btn-hub');
  var btnQual = document.getElementById('btn-qual');
  var btnLock = document.getElementById('btn-lock');

  var authEl = document.getElementById('auth');
  var authCard = document.getElementById('auth-card');
  var authTitle = document.getElementById('auth-title');
  var authSub = document.getElementById('auth-sub');
  var authPw = document.getElementById('auth-pw');
  var authPw2 = document.getElementById('auth-pw2');
  var authRem = document.getElementById('auth-rem');
  var authChk = document.getElementById('auth-chk');
  var authGo = document.getElementById('auth-go');
  var authErr = document.getElementById('auth-err');

  var ws = null;
  var viewW = 1024;
  var viewH = 768;
  var quality = 72;
  var setupMode = false;
  var reconnectTimer = null;
  var resizeTimer = null;
  var lastSentW = 0;
  var lastSentH = 0;
  var showUrlBar = !!APP.toolbar;
  var showTypeBar = true;

  if (showUrlBar) {
    urlForm.className = '';
  }

  /* Reusable image + busy flag so 1 GB iPad Air 1 never piles up JPEG decodes */
  var img = new Image();
  var imgBusy = false;
  var pendingBlob = null;
  var lastObjUrl = null;

  function readTok() {
    try { return sessionStorage.getItem(TOK_KEY) || localStorage.getItem(TOK_KEY) || ''; } catch (e) { return ''; }
  }
  function saveTok(tok, remember) {
    try { localStorage.removeItem(TOK_KEY); sessionStorage.removeItem(TOK_KEY); } catch (e) {}
    if (!tok) return;
    try {
      if (remember === false) sessionStorage.setItem(TOK_KEY, tok);
      else localStorage.setItem(TOK_KEY, tok);
    } catch (e) {}
  }

  function setStatus(txt, ok) {
    statusEl.textContent = txt || '';
    statusEl.className = ok ? 'ok' : '';
  }

  function apiPost(url, body, cb) {
    var x = new XMLHttpRequest();
    x.open('POST', url);
    x.timeout = 15000;
    x.setRequestHeader('Content-Type', 'application/json');
    var tok = readTok();
    if (tok) x.setRequestHeader('X-IPD-Auth', tok);
    x.onload = function () {
      var d = null;
      try { d = JSON.parse(x.responseText); } catch (e) {}
      cb(x.status, d);
    };
    x.onerror = x.ontimeout = function () { cb(0, null); };
    x.send(JSON.stringify(body || {}));
  }

  function apiGet(url, cb) {
    var x = new XMLHttpRequest();
    x.open('GET', url);
    x.timeout = 10000;
    var tok = readTok();
    if (tok) x.setRequestHeader('X-IPD-Auth', tok);
    x.onload = function () {
      var d = null;
      try { d = JSON.parse(x.responseText); } catch (e) {}
      cb(x.status, d);
    };
    x.onerror = x.ontimeout = function () { cb(0, null); };
    x.send();
  }

  function showAuth(isSetup, msg) {
    setupMode = !!isSetup;
    authErr.textContent = msg || '';
    authPw.value = '';
    authPw2.value = '';
    authGo.disabled = false;
    if (setupMode) {
      authTitle.textContent = 'Set a Passcode';
      authSub.textContent = 'Choose a PIN or passcode (4+ characters) to lock your Web Hub.';
      authPw.placeholder = 'New passcode';
      authPw2.className = '';
      authRem.className = 'hidden';
      authGo.textContent = 'Save Passcode';
    } else {
      authTitle.textContent = APP.name + ' is locked';
      authSub.textContent = 'Enter your passcode to unlock this device.';
      authPw.placeholder = 'Passcode';
      authPw2.className = 'hidden';
      authRem.className = '';
      authGo.textContent = 'Unlock';
    }
    authEl.className = '';
  }

  authCard.addEventListener('submit', function (e) {
    e.preventDefault();
    var p1 = authPw.value || '';
    if (p1.length < 4) {
      authErr.textContent = 'Use at least 4 characters';
      return;
    }
    if (setupMode && p1 !== (authPw2.value || '')) {
      authErr.textContent = 'Passcodes do not match';
      return;
    }
    authGo.disabled = true;
    authErr.textContent = '';
    var endpoint = setupMode ? '/api/auth/setup' : '/api/auth/login';
    var remember = setupMode ? true : !!(authChk && authChk.checked);
    apiPost(endpoint, { pin: p1, remember: remember }, function (status, d) {
      if (status === 200 && d && d.ok) {
        authPw.blur();
        authPw2.blur();
        setTimeout(function () {
          saveTok(d.token || '', remember);
          authEl.className = 'hidden';
          connectWS();
        }, 400);
      } else {
        authGo.disabled = false;
        authErr.textContent = (d && d.error) ? d.error : 'Could not unlock';
        authPw.value = '';
      }
    });
  });

  function drawBlob(blob) {
    if (imgBusy) {
      pendingBlob = blob;
      return;
    }
    imgBusy = true;
    var url = URL.createObjectURL(blob);
    img.onload = function () {
      if (lastObjUrl) {
        try { URL.revokeObjectURL(lastObjUrl); } catch (e) {}
      }
      lastObjUrl = url;
      ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
      imgBusy = false;
      if (pendingBlob) {
        var next = pendingBlob;
        pendingBlob = null;
        drawBlob(next);
      }
    };
    img.onerror = function () {
      try { URL.revokeObjectURL(url); } catch (e) {}
      imgBusy = false;
    };
    img.src = url;
  }

  function sendMsg(obj) {
    if (ws && ws.readyState === 1) {
      ws.send(JSON.stringify(obj));
    }
  }

  function sendResize(immediate) {
    var sw = Math.round(stageEl.clientWidth || window.innerWidth);
    var sh = Math.round(stageEl.clientHeight || window.innerHeight);
    if (sw < 200 || sh < 200) return;
    var go = function () {
      resizeTimer = null;
      if (!ws || ws.readyState !== 1) return;
      if (Math.abs(sw - lastSentW) < 4 && Math.abs(sh - lastSentH) < 4) return;
      lastSentW = sw;
      lastSentH = sh;
      sendMsg({ type: 'resize', w: sw, h: sh });
    };
    if (resizeTimer) clearTimeout(resizeTimer);
    if (immediate) go();
    else resizeTimer = setTimeout(go, 150);
  }

  function fitCanvas() {
    var sw = stageEl.clientWidth || window.innerWidth;
    var sh = stageEl.clientHeight || window.innerHeight;
    var scale = Math.min(sw / viewW, sh / viewH);
    canvas.style.width = Math.floor(viewW * scale) + 'px';
    canvas.style.height = Math.floor(viewH * scale) + 'px';
    sendResize(false);
  }
  window.addEventListener('resize', fitCanvas);
  window.addEventListener('orientationchange', function () { setTimeout(fitCanvas, 250); });

  function mapCoords(clientX, clientY) {
    var r = canvas.getBoundingClientRect();
    var x = Math.round((clientX - r.left) * (viewW / r.width));
    var y = Math.round((clientY - r.top) * (viewH / r.height));
    if (x < 0) x = 0;
    if (y < 0) y = 0;
    if (x > viewW - 1) x = viewW - 1;
    if (y > viewH - 1) y = viewH - 1;
    return { x: x, y: y };
  }

  function flashRing(clientX, clientY) {
    ringEl.style.left = clientX + 'px';
    ringEl.style.top = clientY + 'px';
    ringEl.className = 'show';
    setTimeout(function () { ringEl.className = ''; }, 240);
  }

  function connectWS() {
    if (reconnectTimer) { clearTimeout(reconnectTimer); reconnectTimer = null; }
    if (ws) { try { ws.close(); } catch (e) {} ws = null; }
    setStatus('Connecting...', false);
    var proto = location.protocol === 'https:' ? 'wss://' : 'ws://';
    var tok = readTok();
    var url = proto + location.host + '/ws?app=' + encodeURIComponent(APP.id) +
      (tok ? ('&token=' + encodeURIComponent(tok)) : '');
    ws = new WebSocket(url);
    ws.binaryType = 'blob';
    ws.onopen = function () {
      setStatus('', true);
      lastSentW = 0;
      lastSentH = 0;
      sendResize(true);
    };
    ws.onmessage = function (ev) {
      if (typeof ev.data === 'string') {
        var m = null;
        try { m = JSON.parse(ev.data); } catch (e) {}
        if (!m) return;
        if (m.type === 'meta') {
          if (m.w && m.h && (m.w !== viewW || m.h !== viewH)) {
            viewW = m.w;
            viewH = m.h;
            canvas.width = viewW;
            canvas.height = viewH;
          }
          if (m.quality) {
            quality = m.quality;
            btnQual.textContent = quality >= 70 ? 'HQ' : 'Fast';
          }
          if (typeof m.mobile === 'boolean' && btnUa) {
            btnUa.textContent = m.mobile ? 'Mobile' : 'Desktop';
            btnUa.className = m.mobile ? 'kbtn on' : 'kbtn';
          }
          if (m.url && document.activeElement !== urlIn) {
            urlIn.value = m.url;
          }
          fitCanvas();
        } else if (m.type === 'url') {
          if (m.url && document.activeElement !== urlIn) {
            urlIn.value = m.url;
          }
        } else if (m.type === 'input_focus') {
          if (m.focused) {
            dockOpenBtn.className = 'ready';
            dockOpenBtn.textContent = m.isPassword ? 'Type Password' : 'Tap to Type';
            typeIn.type = m.isPassword ? 'password' : 'text';
            typeIn.placeholder = m.isPassword ? 'Type password (tap Type or Send)...' : 'Type text or message...';
          } else {
            dockOpenBtn.className = '';
            dockOpenBtn.textContent = 'Controls';
            typeIn.type = 'text';
            typeIn.placeholder = 'Type text or message...';
          }
        }
      } else if (ev.data instanceof Blob) {
        drawBlob(ev.data);
      }
    };
    ws.onclose = function () {
      setStatus('Reconnecting...', false);
      checkAuthAndConnect(1500);
    };
    ws.onerror = function () {
      try { ws.close(); } catch (e) {}
    };
  }

  function checkAuthAndConnect(delayMs) {
    if (reconnectTimer) clearTimeout(reconnectTimer);
    reconnectTimer = setTimeout(function () {
      apiGet('/api/auth/status', function (status, d) {
        if (status !== 200 || !d) {
          setStatus('Server unreachable — retrying...', false);
          checkAuthAndConnect(3000);
          return;
        }
        if (!d.configured) {
          showAuth(true);
        } else if (!d.authenticated) {
          showAuth(false);
        } else {
          authEl.className = 'hidden';
          connectWS();
        }
      });
    }, delayMs || 0);
  }

  /* ---- Touch gestures tuned for iPad Air 1 ---- */
  var touchState = null;
  var lastTapTime = 0;
  var lastTapPos = null;

  canvas.addEventListener('touchstart', function (e) {
    if (e.touches.length !== 1) return;
    e.preventDefault();
    var t = e.touches[0];
    var st = {
      startX: t.clientX,
      startY: t.clientY,
      lastX: t.clientX,
      lastY: t.clientY,
      startTime: Date.now(),
      moved: false,
      longFired: false,
      timer: null
    };
    st.timer = setTimeout(function () {
      if (touchState === st && !st.moved) {
        st.longFired = true;
        var p = mapCoords(st.startX, st.startY);
        flashRing(st.startX, st.startY);
        sendMsg({ type: 'click', x: p.x, y: p.y, button: 'right', clicks: 1 });
      }
    }, 520);
    touchState = st;
  }, false);

  canvas.addEventListener('touchmove', function (e) {
    if (!touchState || e.touches.length !== 1) return;
    e.preventDefault();
    var t = e.touches[0];
    var totalDx = t.clientX - touchState.startX;
    var totalDy = t.clientY - touchState.startY;
    if (!touchState.moved && (Math.abs(totalDx) > 8 || Math.abs(totalDy) > 8)) {
      touchState.moved = true;
      if (touchState.timer) { clearTimeout(touchState.timer); touchState.timer = null; }
    }
    if (touchState.moved && !touchState.longFired) {
      var stepDx = t.clientX - touchState.lastX;
      var stepDy = t.clientY - touchState.lastY;
      touchState.lastX = t.clientX;
      touchState.lastY = t.clientY;
      var p = mapCoords(t.clientX, t.clientY);
      sendMsg({ type: 'wheel', x: p.x, y: p.y, dx: -stepDx * 1.4, dy: -stepDy * 1.8 });
    }
  }, false);

  canvas.addEventListener('touchend', function (e) {
    if (!touchState) return;
    e.preventDefault();
    var st = touchState;
    touchState = null;
    if (st.timer) clearTimeout(st.timer);
    if (!st.moved && !st.longFired) {
      var p = mapCoords(st.startX, st.startY);
      var now = Date.now();
      var isDouble = lastTapPos && (now - lastTapTime < 350) &&
        Math.abs(st.startX - lastTapPos.x) < 24 && Math.abs(st.startY - lastTapPos.y) < 24;
      lastTapTime = now;
      lastTapPos = { x: st.startX, y: st.startY };
      sendMsg({ type: 'click', x: p.x, y: p.y, button: 'left', clicks: isDouble ? 2 : 1 });
    }
  }, false);

  /* ---- Desktop mouse & keyboard fallback ---- */
  canvas.addEventListener('mousedown', function (e) {
    var p = mapCoords(e.clientX, e.clientY);
    var btn = e.button === 2 ? 'right' : 'left';
    sendMsg({ type: 'click', x: p.x, y: p.y, button: btn, clicks: e.detail > 1 ? 2 : 1 });
  });
  canvas.addEventListener('contextmenu', function (e) { e.preventDefault(); });
  canvas.addEventListener('wheel', function (e) {
    e.preventDefault();
    var p = mapCoords(e.clientX, e.clientY);
    sendMsg({ type: 'wheel', x: p.x, y: p.y, dx: e.deltaX, dy: e.deltaY });
  }, false);

  document.addEventListener('keydown', function (e) {
    if (authEl.className !== 'hidden') return;
    if (document.activeElement === typeIn || document.activeElement === urlIn) return;
    if (e.key === 'Backspace' || e.key === 'Enter' || e.key === 'Escape' || e.key === 'Tab' ||
        e.key === 'ArrowUp' || e.key === 'ArrowDown' || e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
      e.preventDefault();
      sendMsg({ type: 'key', key: e.key, code: e.code || e.key, vk: e.keyCode || 0 });
    } else if (e.key && e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) {
      e.preventDefault();
      sendMsg({ type: 'text', value: e.key, enter: false });
    }
  });

  /* ---- Top iPad keyboard & browser dock ---- */
  function syncTypeBar() {
    typeForm.className = showTypeBar ? '' : 'hidden';
    if (btnTypeToggle) btnTypeToggle.className = showTypeBar ? 'kbtn on' : 'kbtn';
    fitCanvas();
  }

  dockOpenBtn.addEventListener('click', function () {
    dockEl.className = '';
    if (dockOpenBtn.className === 'ready' && !showTypeBar) {
      showTypeBar = true;
    }
    syncTypeBar();
    if (dockOpenBtn.className === 'ready') {
      typeIn.focus();
    }
  });

  if (btnTypeToggle) {
    btnTypeToggle.addEventListener('click', function () {
      if (showTypeBar) {
        typeIn.blur();
        showTypeBar = false;
        setTimeout(syncTypeBar, 250);
      } else {
        showTypeBar = true;
        syncTypeBar();
        typeIn.focus();
      }
    });
  }

  dockCloseBtn.addEventListener('click', function () {
    typeIn.blur();
    urlIn.blur();
    setTimeout(function () {
      dockEl.className = 'collapsed';
      fitCanvas();
    }, 350);
  });

  btnUrlToggle.addEventListener('click', function () {
    showUrlBar = !showUrlBar;
    urlForm.className = showUrlBar ? '' : 'hidden';
    fitCanvas();
    if (showUrlBar) {
      urlIn.focus();
      urlIn.select();
    }
  });

  if (btnUa) {
    btnUa.addEventListener('click', function () {
      sendMsg({ type: 'nav', action: 'ua' });
    });
  }

  urlForm.addEventListener('submit', function (e) {
    e.preventDefault();
    var dest = (urlIn.value || '').trim();
    if (!dest) return;
    sendMsg({ type: 'nav', action: 'goto', url: dest });
    urlIn.blur();
    setTimeout(function () { dockEl.className = 'collapsed'; fitCanvas(); }, 350);
  });

  btnBack.addEventListener('click', function () { sendMsg({ type: 'nav', action: 'back' }); });
  btnFwd.addEventListener('click', function () { sendMsg({ type: 'nav', action: 'forward' }); });
  btnHome.addEventListener('click', function () { sendMsg({ type: 'nav', action: 'home' }); });
  if (btnNative && /[?&]mode=chromium\b/.test(location.search || '')) {
    btnNative.className = 'kbtn on';
    btnNative.addEventListener('click', function () {
      location.href = '/app/' + encodeURIComponent(APP.id);
    });
  }
  if (btnPin) {
    btnPin.addEventListener('click', function () {
      var curUrl = (urlIn.value || '').trim();
      if (!curUrl || curUrl === 'about:blank') return;
      var name = window.prompt('Name for this new PWA tab:', curUrl.replace(/^https?:\/\/(www\.)?/i, '').split('/')[0]);
      if (!name) return;
      apiGet('/api/settings', function (st, d) {
        if (st !== 200 || !d || !d.apps) return;
        var list = d.apps.slice();
        list.push({ name: name, url: curUrl, color: '#2563EB', glyph: name.charAt(0).toUpperCase(), toolbar: true, keep_alive: false });
        apiPost('/api/settings', { apps: list }, function (st2) {
          if (st2 === 200) {
            setStatus('Pinned "' + name + '" as PWA tab', false);
            setTimeout(function () { setStatus('', true); }, 2200);
          }
        });
      });
    });
  }
  btnHub.addEventListener('click', function () { location.href = '/'; });

  function sendTyped(withEnter) {
    var v = typeIn.value;
    if (v) {
      sendMsg({ type: 'text', value: v, enter: !!withEnter });
      typeIn.value = '';
    } else if (withEnter) {
      sendMsg({ type: 'key', key: 'Enter', code: 'Enter', vk: 13 });
    }
  }

  typeForm.addEventListener('submit', function (e) {
    e.preventDefault();
    sendTyped(true);
  });

  btnInsert.addEventListener('click', function () {
    sendTyped(false);
  });

  var kbtns = document.querySelectorAll('.kbtn[data-key]');
  for (var i = 0; i < kbtns.length; i++) {
    (function (b) {
      b.addEventListener('click', function () {
        sendMsg({
          type: 'key',
          key: b.getAttribute('data-key'),
          code: b.getAttribute('data-key'),
          vk: parseInt(b.getAttribute('data-vk') || '0', 10)
        });
      });
    })(kbtns[i]);
  }

  btnReload.addEventListener('click', function () {
    sendMsg({ type: 'nav', action: 'reload' });
  });

  btnQual.addEventListener('click', function () {
    var nextQ = quality >= 70 ? 50 : 78;
    sendMsg({ type: 'nav', action: 'quality', quality: nextQ });
  });

  btnLock.addEventListener('click', function () {
    typeIn.blur();
    urlIn.blur();
    setTimeout(function () {
      dockEl.className = 'collapsed';
      saveTok('', false);
      apiPost('/api/auth/logout', {}, function () {
        if (ws) { try { ws.close(); } catch (e) {} }
        showAuth(false);
      });
    }, 350);
  });

  /* iOS 12 PWAs suspend sockets when backgrounded; reconnect cleanly on resume */
  function ensureConnectedOnResume() {
    if (authEl.className !== 'hidden') return;
    if (!ws || ws.readyState !== 1) {
      checkAuthAndConnect(100);
    }
    fitCanvas();
  }
  document.addEventListener('visibilitychange', function () {
    if (!document.hidden) ensureConnectedOnResume();
  });
  window.addEventListener('pageshow', ensureConnectedOnResume);
  window.addEventListener('focus', ensureConnectedOnResume);

  fitCanvas();
  checkAuthAndConnect(0);
})();
