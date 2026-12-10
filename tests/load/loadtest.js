// tests/load/loadtest.js - Kịch bản kiểm thử chịu tải Grafana k6 chạy đồng thời HTTP read, luồng play nhạc qua Kafka và WebSocket
import http from 'k6/http';
import ws from 'k6/ws';
import { check, sleep } from 'k6';

const BASE_URL = __ENV.BASE_URL || 'http://192.168.1.10';
const WS_BASE_URL = BASE_URL.replace(/^http/, 'ws');
const TARGET_VUS = Number(__ENV.VUS || 30);
const PLAY_RPS = Number(__ENV.PLAY_RPS || 5);
const WS_VUS = Number(__ENV.WS_VUS || 30);
const DURATION = __ENV.DURATION || '30s';

export const options = {
  scenarios: {
    // 1. Do luong doc HTTP: Readiness + Trending + Recommendations (VM1 Web + VM3 Postgres/Redis)
    http_read: {
      executor: 'ramping-vus',
      exec: 'testHttpRead',
      startVUs: Math.min(5, TARGET_VUS),
      stages: [
        { duration: '15s', target: TARGET_VUS },
        { duration: DURATION, target: TARGET_VUS },
        { duration: '10s', target: 0 },
      ],
    },
    // 2. Do luong ghi nghe nhac -> Kafka (VM4) -> Recommender (VM2) -> Redis/Postgres (VM3)
    play_pipeline: {
      executor: 'constant-arrival-rate',
      exec: 'testPlayPipeline',
      rate: PLAY_RPS,
      timeUnit: '1s',
      duration: DURATION,
      preAllocatedVUs: Math.max(10, PLAY_RPS),
      maxVUs: Math.max(50, PLAY_RPS * 3),
    },
    // 3. Do chiu tai ket noi WebSocket dong thoi (VM1 Realtime + Redis Pub/Sub)
    ws_realtime: {
      executor: 'constant-vus',
      exec: 'testWebSocket',
      vus: WS_VUS,
      duration: DURATION,
    },
  },
  thresholds: {
    http_req_failed: ['rate<0.01'],
    http_req_duration: ['p(95)<500'],
    'http_req_duration{api:for_you}': ['p(95)<600'],
    'http_req_duration{api:song_play}': ['p(95)<600'],
    ws_connecting: ['p(95)<1000'],
    checks: ['rate>0.99'],
  },
};

function getCookieValue(res, name) {
  const arr = res.cookies && res.cookies[name];
  return arr && arr.length > 0 ? arr[0].value : '';
}

export function setup() {
  const csrfRes = http.get(`${BASE_URL}/api/v1/auth/csrf/`);
  let csrftoken = getCookieValue(csrfRes, 'csrftoken');
  if (!csrftoken) {
    throw new Error(`Khong lay duoc csrftoken. Status=${csrfRes.status}`);
  }

  let email = __ENV.EMAIL || '';
  let password = __ENV.PASSWORD || '';

  // Neu khong truyen EMAIL/PASSWORD thi tu dong tao 1 tai khoan test tam
  if (!email || !password) {
    const suffix = String(Date.now()).slice(-8);
    const username = `k6u_${suffix}`;
    email = `k6_${suffix}@example.com`;
    password = 'K6LoadTest2026';

    const regRes = http.post(
      `${BASE_URL}/api/v1/auth/register/`,
      JSON.stringify({ username, email, password }),
      {
        headers: {
          Cookie: `csrftoken=${csrftoken}`,
          'Content-Type': 'application/json',
          'X-CSRFToken': csrftoken,
          Referer: BASE_URL,
        },
      }
    );
    if (regRes.status !== 201) {
      throw new Error(`Tu dang ky tai khoan k6 that bai (${regRes.status}): ${regRes.body}`);
    }
    csrftoken = getCookieValue(regRes, 'csrftoken') || csrftoken;
  }

  const loginRes = http.post(
    `${BASE_URL}/api/v1/auth/login/`,
    JSON.stringify({ email, password }),
    {
      headers: {
        Cookie: `csrftoken=${csrftoken}`,
        'Content-Type': 'application/json',
        'X-CSRFToken': csrftoken,
        Referer: BASE_URL,
      },
    }
  );

  const sessionid = getCookieValue(loginRes, 'sessionid');
  const newCsrf = getCookieValue(loginRes, 'csrftoken') || csrftoken;
  if (loginRes.status !== 200 || !sessionid) {
    throw new Error(`Login that bai (${loginRes.status}): ${loginRes.body}`);
  }

  let songId = __ENV.SONG_ID || '';
  if (!songId) {
    const trendingRes = http.get(`${BASE_URL}/api/v1/music/songs/trending/`);
    if (trendingRes.status === 200) {
      const body = trendingRes.json();
      songId = body && body.data && body.data.items && body.data.items[0] ? body.data.items[0].id : '';
    }
  }
  if (!songId) {
    const songsRes = http.get(`${BASE_URL}/api/v1/music/songs/`);
    if (songsRes.status === 200) {
      const body = songsRes.json();
      songId = body && body.data && body.data.items && body.data.items[0] ? body.data.items[0].id : '';
    }
  }
  if (!songId) {
    throw new Error('Khong tim thay bai hat published nao. Hay nap datadump.json hoac truyen -e SONG_ID=<uuid>.');
  }

  return { sessionid, csrftoken: newCsrf, songId, email };
}

function authHeaders(data) {
  return {
    Cookie: `sessionid=${data.sessionid}; csrftoken=${data.csrftoken}`,
    'X-CSRFToken': data.csrftoken,
    'Content-Type': 'application/json',
    Referer: BASE_URL,
  };
}

export function testHttpRead(data) {
  const r1 = http.get(`${BASE_URL}/health/?type=readiness`, { tags: { api: 'health' } });
  check(r1, { 'health 200': (r) => r.status === 200 });

  const r2 = http.get(`${BASE_URL}/api/v1/music/songs/trending/`, {
    headers: authHeaders(data),
    tags: { api: 'trending' },
  });
  check(r2, { 'trending 200': (r) => r.status === 200 });

  const r3 = http.get(`${BASE_URL}/api/v1/recommendations/for-you/?page_size=5`, {
    headers: authHeaders(data),
    tags: { api: 'for_you' },
  });
  check(r3, { 'for-you 200': (r) => r.status === 200 });

  sleep(1);
}

export function testPlayPipeline(data) {
  const res = http.post(
    `${BASE_URL}/api/v1/music/songs/${data.songId}/play/`,
    null,
    {
      headers: authHeaders(data),
      tags: { api: 'song_play' },
    }
  );
  check(res, { 'play 200': (r) => r.status === 200 });
}

export function testWebSocket(data) {
  const url = `${WS_BASE_URL}/ws/chat/global/`;
  const res = ws.connect(
    url,
    {
      headers: {
        Cookie: `sessionid=${data.sessionid}`,
        Origin: BASE_URL,
      },
    },
    function (socket) {
      socket.on('open', () => {
        socket.send(JSON.stringify({ type: 'heartbeat' }));
      });
      socket.setInterval(() => {
        socket.send(JSON.stringify({ type: 'heartbeat' }));
      }, 10000);
      socket.setTimeout(() => {
        socket.close();
      }, 25000);
    }
  );
  check(res, { 'ws 101 Switching Protocols': (r) => r && r.status === 101 });
}
