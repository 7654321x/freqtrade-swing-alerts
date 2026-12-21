import { paperLogin } from './session.js';

// Keep one viewer across Vue route changes. No credentials cross the frame boundary.
const launcher = document.getElementById('ft-swings');
const panel = document.getElementById('ft-swing-panel');
const state = document.getElementById('ft-swing-state');
let frame;

// Use FreqUI's existing BotLogin form. Vue owns authentication, validation and token storage.
if (location.origin === 'http://127.0.0.1:8087' && window.top === window) {
  const login = document.createElement('button');
  login.id = 'ft-paper-login';
  login.type = 'button';
  login.textContent = '用模拟盘配置登录';
  login.title = '同时选择 config-swing4h-dryrun.json 和 config-futures-dryrun.json。仅本机解析，不上传文件。';
  const chooser = document.createElement('input');
  chooser.type = 'file';
  chooser.accept = '.json';
  chooser.multiple = true;
  chooser.hidden = true;
  const info = document.createElement('span');
  info.setAttribute('role', 'status');
  document.getElementById('ft-tools').prepend(info, login, chooser);
  login.onclick = () => {
    if (location.pathname === '/login') chooser.click();
  };
  chooser.onchange = async () => {
    info.textContent = '';
    try {
      const selected = [...chooser.files];
      if (selected.length !== 2 || selected.some(f => f.size > 65536)) throw Error();
      const files = new Map(await Promise.all(selected.map(async f => [f.name, JSON.parse(await f.text())])));
      const url = document.querySelector('#app form #url-input');
      const form = url?.form;
      const fields = form?.querySelectorAll('input');
      const account = paperLogin(files, location.origin, url?.value);
      if (!account || location.pathname !== '/login' || fields?.length !== 4 || fields[1] !== url ||
          fields[0].placeholder !== 'Bot Name' || fields[2].placeholder !== 'Freqtrader' ||
          fields[3].type !== 'password' || form.querySelector('input[name]')) throw Error();
      for (const [index, value] of [[0, account.name], [2, account.username], [3, account.password]]) {
        fields[index].value = value;
        fields[index].dispatchEvent(new Event('input', { bubbles: true }));
      }
      form.requestSubmit();
    } catch {
      info.textContent = '请核对本机地址，同时选择 4H 和合约模拟盘的两个配置文件。';
    } finally {
      chooser.value = '';
    }
  };
}

launcher.addEventListener('click', event => {
  // Preserve normal open-in-new-tab behavior and the non-dialog fallback.
  if (!panel.showModal || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  if (!frame) {
    frame = document.createElement('iframe');
    frame.id = 'ft-swing-viewer';
    frame.title = '多周期顶底预警与行情';
    // Load the matching panel and modules together, including in an existing FreqUI session.
    frame.src = launcher.href + '?view=bands';
    panel.append(frame);
    state.textContent = '连接中';
  }
  launcher.dataset.new = 'false';
  launcher.setAttribute('aria-expanded', 'true');
  panel.showModal();
  frame.contentWindow.postMessage({ type: 'swing:expand' }, location.origin);
});

panel.addEventListener('close', () => {
  launcher.setAttribute('aria-expanded', 'false');
  launcher.focus();
});

window.addEventListener('message', event => {
  if (!frame || event.origin !== location.origin || event.source !== frame.contentWindow) return;
  const message = event.data;
  if (message?.type === 'swing:state') {
    if (launcher.dataset.new === 'true' && !message.fresh && !message.reset) return;
    if (message.fresh && !panel.open) launcher.dataset.new = 'true';
    if (message.reset) launcher.dataset.new = 'false';
    state.textContent = (launcher.dataset.new === 'true' ? '新 · ' : '') + message.text;
    state.dataset.state = message.state;
  } else if (message?.type === 'swing:minimize') {
    panel.close();
  } else if (message?.type === 'swing:stop') {
    panel.close();
    frame.remove();
    frame = null;
    state.textContent = '';
    state.removeAttribute('data-state');
    launcher.dataset.new = 'false';
  }
});
