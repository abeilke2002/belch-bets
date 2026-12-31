// Web Push from the Worker (RFC 8291 message encryption, aes128gcm; RFC 8292 VAPID), with WebCrypto only.
// Used for the per-game "Final" alerts (worker.js finalsTick). push.py sends the noon and 9 AM alerts from the daily run.
export const VAPID_PUBLIC = 'BPAVQJXpHFyXmyZM9tDdpGr-xr38WeGQclGXHidsR6VmCuBsPfIfGOAbxjbk4qfVE_dF-7VgkE8FLMk-7a6XnG0';
const SUB = 'https://belch-bets.odds-model.workers.dev';
const te = new TextEncoder();

export const b64u = {
  enc: buf => btoa(String.fromCharCode(...new Uint8Array(buf))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, ''),
  dec: s => Uint8Array.from(atob(s.replace(/-/g, '+').replace(/_/g, '/') + '==='.slice((s.length + 3) % 4)), c => c.charCodeAt(0)),
};
const concat = (...parts) => {
  const out = new Uint8Array(parts.reduce((n, p) => n + p.length, 0));
  let i = 0;
  for (const p of parts) { out.set(p, i); i += p.length; }
  return out;
};
async function hkdf(salt, ikm, info, bytes) {
  const key = await crypto.subtle.importKey('raw', ikm, 'HKDF', false, ['deriveBits']);
  return new Uint8Array(await crypto.subtle.deriveBits({ name: 'HKDF', hash: 'SHA-256', salt, info }, key, bytes * 8));
}

// The Authorization header: a VAPID JWT for the push service's origin, signed with our private key
export async function vapidAuth(endpoint, privateKey, publicKey = VAPID_PUBLIC) {
  const pub = b64u.dec(publicKey);
  const key = await crypto.subtle.importKey('jwk', { kty: 'EC', crv: 'P-256', d: privateKey, x: b64u.enc(pub.slice(1, 33)),
    y: b64u.enc(pub.slice(33, 65)), ext: true }, { name: 'ECDSA', namedCurve: 'P-256' }, false, ['sign']);
  const part = o => b64u.enc(te.encode(JSON.stringify(o)));
  const unsigned = part({ typ: 'JWT', alg: 'ES256' }) + '.' +
    part({ aud: new URL(endpoint).origin, exp: Math.floor(Date.now() / 1000) + 12 * 3600, sub: SUB });
  const sig = await crypto.subtle.sign({ name: 'ECDSA', hash: 'SHA-256' }, key, te.encode(unsigned));   // raw r||s, as ES256 wants
  return `vapid t=${unsigned}.${b64u.enc(sig)}, k=${publicKey}`;
}

// The encrypted body for one subscription (its p256dh and auth keys): one aes128gcm record
export async function encrypt(text, p256dh, auth) {
  const ua = b64u.dec(p256dh), secret = b64u.dec(auth);
  const eph = await crypto.subtle.generateKey({ name: 'ECDH', namedCurve: 'P-256' }, true, ['deriveBits']);
  const asPub = new Uint8Array(await crypto.subtle.exportKey('raw', eph.publicKey));
  const uaKey = await crypto.subtle.importKey('raw', ua, { name: 'ECDH', namedCurve: 'P-256' }, false, []);
  const shared = new Uint8Array(await crypto.subtle.deriveBits({ name: 'ECDH', public: uaKey }, eph.privateKey, 256));
  const ikm = await hkdf(secret, shared, concat(te.encode('WebPush: info\0'), ua, asPub), 32);
  const salt = crypto.getRandomValues(new Uint8Array(16));
  const cek = await hkdf(salt, ikm, te.encode('Content-Encoding: aes128gcm\0'), 16);
  const nonce = await hkdf(salt, ikm, te.encode('Content-Encoding: nonce\0'), 12);
  const key = await crypto.subtle.importKey('raw', cek, 'AES-GCM', false, ['encrypt']);
  const body = new Uint8Array(await crypto.subtle.encrypt({ name: 'AES-GCM', iv: nonce }, key, concat(te.encode(text), new Uint8Array([2]))));
  const head = new Uint8Array(21 + asPub.length);
  head.set(salt, 0); new DataView(head.buffer).setUint32(16, 4096); head[20] = asPub.length; head.set(asPub, 21);
  return concat(head, body);
}

// Send one alert; returns the push service's HTTP status (201 sent; 404/410 the phone is gone)
export async function sendPush(sub, payload, privateKey, ttl = 6 * 3600) {
  const body = await encrypt(JSON.stringify(payload), sub.keys.p256dh, sub.keys.auth);
  const r = await fetch(sub.endpoint, { method: 'POST', body, headers: {
    authorization: await vapidAuth(sub.endpoint, privateKey), 'content-encoding': 'aes128gcm',
    'content-type': 'application/octet-stream', ttl: String(ttl), urgency: 'high' } });
  return r.status;
}
