#!/bin/sh
# Checks the nginx side of the Bitmaker service rail (conf.d/bitmaker-rail.conf and
# njs/bitmaker-rail.js) in nginx:alpine, set up as the web image does. Needs Docker and curl.
#
#   estela-web/nginx/test.sh
set -eu

here=$(cd "$(dirname "$0")" && pwd)
name=bitmaker-rail-test
port=18089
work=$(mktemp -d)
trap 'docker rm -f "$name" >/dev/null 2>&1 || true; rm -rf "$work"' EXIT

failed=0
check() { # name, then a command that must succeed
    label=$1
    shift
    if "$@"; then echo "PASS $label"; else echo "FAIL $label"; failed=1; fi
}

check 'public/index.html keeps <div id="root"></div>, where the rail goes' \
    grep -q '<div id="root"></div>' "$here/../public/index.html"

mkdir -p "$work/html" "$work/list"
page='<html><head><title>estela</title></head><body><div id="root"></div></body></html>'
printf '%s' "$page" > "$work/html/index.html"
echo 'console.log("rail")' > "$work/html/rail.0123456789ab.js"
echo '[{"id": "estela", "name": "Estela & co"}]' > "$work/list/services.json"

docker run -d --name "$name" -p "127.0.0.1:$port:80" \
    -v "$here/conf.d/bitmaker-rail.conf:/etc/nginx/conf.d/bitmaker-rail.conf:ro" \
    -v "$here/njs:/etc/nginx/njs:ro" \
    -v "$work/html:/usr/share/nginx/html:ro" \
    -v "$work/list:/etc/bitmaker-rail:ro" \
    nginx:alpine sh -c "sed -i '1i load_module modules/ngx_http_js_module.so;' /etc/nginx/nginx.conf && exec nginx -g 'daemon off;'" >/dev/null
for _ in 1 2 3 4 5 6 7 8 9 10; do curl -s -o /dev/null "http://127.0.0.1:$port/" && break; sleep 1; done

token() { printf 'x.%s.sig' "$(printf '%s' "$1" | base64 | tr '+/' '-_' | tr -d '=\n')"; }
get() { # [token]
    if [ $# -gt 0 ]; then curl -s -H "Authorization: Bearer $1" "http://127.0.0.1:$port/"; else curl -s "http://127.0.0.1:$port/"; fi
}
has() { printf '%s' "$1" | grep -qF -- "$2"; }

signed_in=$(get "$(token '{"email":"ana@example.com"}')")
check 'signed in: the rail by its hashed name in <head>' has "$signed_in" '<script src="/rail.0123456789ab.js"></script></head>'
check 'signed in: the rail with the email' has "$signed_in" '<bitmaker-rail current="estela" home-url="https://www.bitmaker.la/#ecosystem"'
check 'signed in: the email' has "$signed_in" 'user-email="ana@example.com"'
check 'signed in: the list, escaped' has "$signed_in" 'services="[{&quot;id&quot;:&quot;estela&quot;,&quot;name&quot;:&quot;Estela &amp; co&quot;}]"'
check 'signed in: the root beside the rail' has "$signed_in" '<div id="root" style="flex:1;'

evil=$(get "$(token '{"email":"a\"><script>x</script>@x.co"}')")
check 'an email with markup comes out escaped' has "$evil" 'user-email="a&quot;&gt;&lt;script&gt;x&lt;/script&gt;@x.co"'

check 'no token: page unchanged' test "$(get)" = "$page"
check 'a token without email: page unchanged' test "$(get "$(token '{"sub":"1"}')")" = "$page"
check 'a token that is not one: page unchanged' test "$(get 'abc.d!e.f')" = "$page"
rm "$work/list/services.json"
check 'no list of products: page unchanged' test "$(get "$(token '{"email":"ana@example.com"}')")" = "$page"
echo '[{"id": "estela", "name": "Estela & co"}]' > "$work/list/services.json"
rm "$work/html/rail.0123456789ab.js"
check 'no rail.<hash>.js: page unchanged' test "$(get "$(token '{"email":"ana@example.com"}')")" = "$page"

exit "$failed"
