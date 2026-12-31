import { createServer } from 'node:http';
import fs from 'node:fs/promises';
import path from 'node:path';
import { spawn } from 'node:child_process';
const root = path.resolve('dist');
const deployment = JSON.parse(
  await fs.readFile('infra/deployment.json', 'utf8'),
);
// Only published keys are proxied, to URLs built here from the manifest.
const { objects } = JSON.parse(await fs.readFile('data/media.json', 'utf8'));
const published = new Map(
  Object.keys(objects).map((key) => [
    `/${key}`,
    new URL(key, deployment.productionUrl).href,
  ]),
);
// Each published file is read from the live site once a run, then served from
// memory: every page load asks for its artwork again, and that is our own server.
const media = new Map();
let mediaRequests = 0;
let mediaFetches = 0;
async function fetchMedia(url) {
  mediaFetches += 1;
  const response = await fetch(url);
  return {
    ok: response.ok,
    status: response.status,
    type: response.headers.get('content-type') || 'application/octet-stream',
    body: Buffer.from(await response.arrayBuffer()),
  };
}
async function readMedia(url) {
  mediaRequests += 1;
  if (!media.has(url)) media.set(url, fetchMedia(url));
  try {
    const file = await media.get(url);
    if (!file.ok) media.delete(url); // a failed answer is asked for again
    return file;
  } catch (error) {
    media.delete(url);
    throw error;
  }
}
const mime = {
  '.html': 'text/html',
  '.js': 'text/javascript',
  '.css': 'text/css',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.webp': 'image/webp',
  '.json': 'application/json',
};
const server = createServer(async (req, res) => {
  try {
    const name = decodeURIComponent(
      new URL(req.url, 'http://localhost').pathname,
    );
    // Media is never part of the build; the pages reference published URLs.
    const mediaUrl = published.get(name);
    if (mediaUrl) {
      const file = await readMedia(mediaUrl);
      res.writeHead(file.status, { 'content-type': file.type }).end(file.body);
      return;
    }
    const target = path.resolve(
      root,
      '.' + name + (name.endsWith('/') ? 'index.html' : ''),
    );
    if (!target.startsWith(root + path.sep)) {
      res.writeHead(403).end();
      return;
    }
    const body = await fs.readFile(target);
    res
      .writeHead(200, {
        'content-type':
          mime[path.extname(target)] || 'application/octet-stream',
      })
      .end(body);
  } catch {
    res.writeHead(404).end('Not found');
  }
});
await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
const origin = `http://127.0.0.1:${server.address().port}`;
function run(script, env) {
  const child = spawn(process.execPath, [script], {
    stdio: 'inherit',
    env: { ...process.env, ...env },
  });
  return new Promise((resolve, reject) => {
    child.on('error', reject);
    child.on('exit', (code) => resolve(code ?? 1));
  });
}
try {
  process.exitCode = await run('tools/check-gallery.mjs', {
    GALLERY_TEST_URL: origin,
  });
  if (process.exitCode === 0)
    process.exitCode = await run(
      'experiments/virtual-visit/verify-playback.mjs',
      {
        VISIT_TEST_URL: origin + '/visit/#room=rawblocks--rb-coda',
      },
    );
} finally {
  console.log(
    `Published media: ${mediaRequests} requests, ${mediaFetches} read from the live site`,
  );
  server.closeAllConnections();
  await new Promise((resolve) => server.close(resolve));
}
