// FreqUI 3.1.3 loginInfo.ts and ftbotwrapper.ts. Only use the selected local server.
// Never guess a different bot, persist credentials, or follow a URL from storage.
export function localLogin(host, origin) {
  try {
    const storage = host.localStorage;
    const id = storage.getItem('ftSelectedBot');
    if (!id) return null;
    const bots = JSON.parse(storage.getItem('ftAuthLoginInfo') || '{}');
    if (!Object.hasOwn(bots, id)) return null;
    const bot = bots[id];
    if (!(bot.apiUrl === null || typeof bot.apiUrl === 'string')) return null;
    const url = new URL(bot.apiUrl || '/', origin);
    if (url.origin !== origin || url.username || url.password || url.search || url.hash ||
        !['/', '/api/v1', '/api/v1/'].includes(url.pathname)) return null;
    if (typeof bot.accessToken !== 'string' || !bot.accessToken) return null;
    return {
      id, access: bot.accessToken,
      refresh: typeof bot.refreshToken === 'string' ? bot.refreshToken : '',
    };
  } catch {
    return null;
  }
}

// Only resolve the explicit, two-file paper configuration selected by the user.
// Do not follow file paths, accept a remote API URL or send the files to a server.
export function paperLogin(files, origin, apiUrl) {
  if (origin !== 'http://127.0.0.1:8087' || apiUrl !== origin || files.size !== 2) return null;
  const paper = files.get('config-swing4h-dryrun.json');
  const base = files.get('config-futures-dryrun.json');
  if (paper?.dry_run !== true || base?.dry_run !== true || paper.strategy !== 'Swing4hPaper' ||
      paper.add_config_files?.length !== 1 || paper.add_config_files[0] !== 'config-futures-dryrun.json' ||
      base.add_config_files || [paper, base].some(c => c.api_server?.listen_ip_address !== '127.0.0.1')) {
    return null;
  }
  const api = { ...base.api_server, ...paper.api_server };
  if (api.enabled !== true || api.listen_port !== 8087 ||
      typeof api.username !== 'string' || !api.username ||
      typeof api.password !== 'string' || !api.password) return null;
  return { name: 'Swing 4H Paper', username: api.username, password: api.password };
}
