// Expects an item with the same shape as parsed.json
// Returns: [{ json: { status, headers, body } }]

async function buildCookieHeader(cookiesMap) {
    if (!cookiesMap || typeof cookiesMap !== 'object') return undefined;
    // Join map to a cookie header string: key=value; key2=value2
    const parts = [];
    for (const [k, v] of Object.entries(cookiesMap)) {
      // Skip empty/undefined
      if (v === undefined || v === null) continue;
      parts.push(`${k}=${v}`);
    }
    return parts.length ? parts.join('; ') : undefined;
  }
  
  function buildQueryParams(params) {
    if (!params || typeof params !== 'object') return undefined;
    const qs = {};
    for (const [k, arr] of Object.entries(params)) {
      // n8n httpRequest supports arrays for repeated params
      if (Array.isArray(arr)) qs[k] = arr;
      else qs[k] = String(arr);
    }
    return Object.keys(qs).length ? qs : undefined;
  }
  
  function normalizeHeaders(headers) {
    if (!headers || typeof headers !== 'object') return {};
    // Drop headers that can break server-side requests or are unnecessary outside a browser
    const drop = new Set([
      'sec-ch-ua',
      'sec-ch-ua-mobile',
      'sec-ch-ua-platform',
      'sec-fetch-dest',
      'sec-fetch-mode',
      'sec-fetch-site',
      'priority',
    ]);
    const out = {};
    for (const [k, v] of Object.entries(headers)) {
      if (v === undefined || v === null) continue;
      if (drop.has(k.toLowerCase())) continue;
      out[k] = v;
    }
    return out;
  }
  
  async function doRequest(input) {
    const method = (input.method || 'GET').toUpperCase();
    const url = input?.url?.full || input?.url || '';
    if (!url) {
      throw new Error('Missing url.full in input');
    }
  
    // Headers
    const headers = normalizeHeaders(input.headers || {});
  
    // Cookies
    // If "Cookie" header is not present, synthesize it from cookies map
    if (!headers.Cookie && !headers.cookie) {
      const cookieHeader = await buildCookieHeader(input.cookies);
      if (cookieHeader) headers['Cookie'] = cookieHeader;
    }
  
    // Querystring
    const qs = buildQueryParams(input?.url?.params);
  
    // Body is not present in your example, but support it if provided
    const hasBody = input?.body?.present && input?.body?.text != null;
    let body;
    let json = false;
    if (hasBody) {
      // Try to detect JSON
      try {
        body = JSON.parse(input.body.text);
        json = true;
      } catch {
        body = input.body.text;
        json = false;
        if (!headers['Content-Type'] && !headers['content-type']) {
          headers['Content-Type'] = 'text/plain';
        }
      }
    }
  
    const options = {
      method,
      url,          // n8n http helper accepts "url"
      headers,
      qs,
      // If json is true, httpRequest will serialize and set content-type; otherwise body is sent as-is
      ...(json ? { json: true, body } : hasBody ? { body } : {}),
      // Parse JSON response when possible; if not JSON, we’ll catch and return raw text
      returnFullResponse: true,
    };
  
    // Prefer the Code node helper (available in recent n8n versions)
    // Fallback to this.helpers.httpRequest if necessary.
    let res;
    if (typeof this.httpRequest === 'function') {
      res = await this.httpRequest(options);
    } else if (this?.helpers?.httpRequest) {
      res = await this.helpers.httpRequest(options);
    } else {
      throw new Error('No httpRequest helper available in this n8n version');
    }
  
    // Normalize output
    const status = res.statusCode ?? res.status ?? 200;
    const headersOut = res.headers || {};
    let bodyOut = res.data ?? res.body;
  
    // If body is a Buffer or string that looks like JSON, try parsing
    if (typeof bodyOut === 'string') {
      try {
        bodyOut = JSON.parse(bodyOut);
      } catch {
        // keep as text
      }
    }
  
    return { status, headers: headersOut, body: bodyOut };
  }
  
  const items = $input.all(); // read all incoming items
  if (!items.length) {
    return [{ json: { error: 'No input items' } }];
  }
  
  // Use the first item’s JSON (your parsed.json shape)
  const input = items[0].json;
  const result = await doRequest(input);
  return [{ json: result }];