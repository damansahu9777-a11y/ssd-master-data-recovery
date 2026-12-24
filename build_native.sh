#!/usr/bin/env bash
set -euo pipefail
echo "Compiling native/fast_scanner.cpp -> native/libfast_scanner.so ..."
g++ -O3 -std=c++17 -shared -fPIC native/fast_scanner.cpp -o native/libfast_scanner.so
ls -lh native/libfast_scanner.so
