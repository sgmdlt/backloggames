#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
npm ci --no-audit --no-fund
static=backlog/web/static
node_modules/.bin/tailwindcss -i scripts/tailwind.css -o "$static/app.css" --minify
cp node_modules/htmx.org/dist/htmx.min.js "$static/htmx.min.js"
cp node_modules/flowbite/dist/flowbite.min.js "$static/flowbite.min.js"
cp node_modules/htmx.org/LICENSE "$static/HTMX-LICENSE"
cp node_modules/flowbite/LICENSE.md "$static/FLOWBITE-LICENSE"
cp node_modules/tailwindcss/LICENSE "$static/TAILWIND-LICENSE"
