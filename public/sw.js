'use strict';
// 公開ファイルを変更したらCACHEの版を上げ、app.jsのVERSIONも合わせる。skipWaitingはページからの明示指示のときだけ行う。
const CACHE='event-nav-v8';const FILES=['./','./index.html','./app.css','./app.js','./manifest.webmanifest','./icon-192.png','./icon-512.png'];
const URLS=FILES.map(f=>new URL(f,self.registration.scope).href);
// cache:'reload'でHTTPキャッシュ上の旧版混入を防ぐ。1件でも失敗すればインストール全体が失敗し、旧版が使われ続ける。
self.addEventListener('install',e=>e.waitUntil(caches.open(CACHE).then(c=>c.addAll(FILES.map(f=>new Request(f,{cache:'reload'}))))));
self.addEventListener('activate',e=>e.waitUntil(caches.keys().then(keys=>Promise.all(keys.filter(k=>k.startsWith('event-nav-')&&k!==CACHE).map(k=>caches.delete(k)))).then(()=>self.clients.claim())));
self.addEventListener('message',e=>{if(e.data==='skipWaiting')self.skipWaiting()});
self.addEventListener('fetch',e=>{const r=e.request;if(r.method!=='GET')return;const u=new URL(r.url);u.hash='';const hit=URLS.includes(u.href),base=new URL(self.registration.scope).pathname,nav=r.mode==='navigate'&&u.origin===self.location.origin&&(u.pathname===base||u.pathname===base+'index.html');if(!hit&&!nav)return;
// トップとindex.htmlへのナビゲーション（クエリ付き起動など）は事前キャッシュ済みのindex.htmlで応答する。
e.respondWith(caches.open(CACHE).then(async c=>(hit&&await c.match(u.href))||(nav&&(await c.match(URLS[1])||await c.match(URLS[0])))||fetch(r)))});
