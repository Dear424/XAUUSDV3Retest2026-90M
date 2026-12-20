#!/bin/bash
cd /root/utsaha_v2 || exit 1
echo "=== Utsaha V2 Readiness Check ==="
python3 tests_utsaha.py || { echo "=== NOT READY (tests failed) ==="; exit 1; }
echo "service: $(systemctl is-active utsaha-v2.service)"
sha256sum utsaha_v2_spec.json
echo "--- last events ---"; tail -n 3 shadow_trades.jsonl 2>/dev/null || echo "(no events yet)"
free -h | grep Mem
echo "=== READY ==="
