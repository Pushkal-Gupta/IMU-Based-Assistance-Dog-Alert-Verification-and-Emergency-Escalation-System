#!/usr/bin/env bash
# Build paper/build/main.pdf (Elsevier elsarticle, review mode with line
# numbers) and paper/build/main-no-line-numbers.pdf with Tectonic.
set -euo pipefail
cd "$(dirname "$0")/.."
rm -rf build/src && mkdir -p build/src
cp -R main.tex references.bib sections figures generated build/src/
[ -f supplement.tex ] && cp -R supplement.tex supplement build/src/
cd build/src
tectonic -X compile main.tex --keep-logs
cp main.pdf ../main.pdf
cp main.log ../main.log
echo "wrote paper/build/main.pdf"
sed -i.bak 's/^\\linenumbers$//' main.tex
tectonic -X compile main.tex
cp main.pdf ../main-no-line-numbers.pdf
echo "wrote paper/build/main-no-line-numbers.pdf"
if [ -f supplement.tex ]; then
  tectonic -X compile supplement.tex --keep-logs
  cp supplement.pdf ../supplement.pdf
  echo "wrote paper/build/supplement.pdf"
fi
