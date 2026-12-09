#!/usr/bin/env bash
# Build the Results in Engineering manuscript: paper/rineng/build/{main,main-no-line-numbers,supplement}.pdf.
# Shares references, figures and generated numbers with paper/.
set -euo pipefail
cd "$(dirname "$0")"
rm -rf build/src && mkdir -p build/src
cp -R main.tex sections supplement.tex supplement build/src/
cp -R ../references.bib ../figures ../generated build/src/
cd build/src
tectonic -X compile main.tex --keep-logs && cp main.pdf ../main.pdf
sed -i.bak 's/^\\linenumbers$//' main.tex && tectonic -X compile main.tex && cp main.pdf ../main-no-line-numbers.pdf
tectonic -X compile supplement.tex && cp supplement.pdf ../supplement.pdf
echo "wrote paper/rineng/build/"
