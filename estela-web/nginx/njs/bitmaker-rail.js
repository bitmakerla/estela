// The Bitmaker service rail inside estela's page: what ../conf.d/bitmaker-rail.conf puts into
// index.html as it goes out. The page then comes with the rail drawn, and the app
// (src/shared/bitmakerRail) only listens to it.
//
// Only when all three are there:
//   - /usr/share/nginx/html/rail.js, put in the image by its CI build (bitmaker-cloud-deploy
//     build-rail.yml, from a bitmaker-launcher tag rail-vX.Y.Z);
//   - the cluster's list of products, mounted at /etc/bitmaker-rail/services.json;
//   - who is signed in: the gate's ID token in the Authorization header.
// Otherwise the page goes out unchanged, and the app loads the rail from the launcher.

import crypto from 'crypto';
import fs from 'fs';

const RAIL_JS = '/usr/share/nginx/html/rail.js';
const SERVICES_FILE = '/etc/bitmaker-rail/services.json';
const HOME_URL = 'https://www.bitmaker.la/#ecosystem';

function attr(s) {
    return s.replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

// The email in the gate's ID token. Not verified: it is only shown in the rail, and the route
// drops any Authorization the browser sends before the gate adds its own. The API verifies it.
function email(r) {
    const m = /^Bearer [^.]+\.([^.]+)\./.exec(r.headersIn['Authorization'] || '');
    if (!m) return '';
    try {
        const claims = JSON.parse(Buffer.from(m[1], 'base64url').toString());
        return typeof claims.email === 'string' ? claims.email : '';
    } catch (e) {
        return '';
    }
}

// What the rail needs, or null when it does not go inside this page. Read on every page: the
// list is small, and a new one reaches the page without a restart.
function rail(r) {
    const user = email(r);
    if (!user) return null;
    try {
        return {
            services: JSON.stringify(JSON.parse(fs.readFileSync(SERVICES_FILE, 'utf8'))),
            version: crypto.createHash('sha1').update(fs.readFileSync(RAIL_JS)).digest('hex').slice(0, 12),
            email: user,
        };
    } catch (e) {
        return null;
    }
}

// Before </head>: rail.js, not deferred, so the rail is drawn in the first paint. Its URL changes
// with its content because the cluster's nginx config caches .js files for a year. And the body's
// margin, which the app's styles only take away once its bundle has run: until then the rail
// would sit 8px in, and jump.
function head(r) {
    const on = rail(r);
    return on ? `<style>body{margin:0}</style><script src="/rail.js?v=${on.version}"></script>` : '';
}

// In place of <div id="root"></div> (public/index.html): the rail, and beside it the root the app
// renders into. On phones the rail is a bar along the bottom, and the root makes room for it.
function body(r) {
    const on = rail(r);
    if (!on) return '<div id="root"></div>';
    return '<div style="display:flex">'
        + `<bitmaker-rail current="estela" home-url="${attr(HOME_URL)}" services="${attr(on.services)}"`
        + ` account user-email="${attr(on.email)}"></bitmaker-rail>`
        + '<div id="root" style="flex:1;min-width:0;padding-bottom:var(--bitmaker-rail-height,0px)"></div>'
        + '</div>';
}

export default { head, body };
