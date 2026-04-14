#!/bin/bash
echo "=== Press keys on the SayoDevice for the next 15 seconds ==="
for ev in event6 event7 event8 event9; do
    echo "--- /dev/input/$ev ---"
    timeout 3 od -An -tx1 -w24 "/dev/input/$ev" 2>&1 | head -3
    if [ ${PIPESTATUS[0]} -eq 0 ]; then
        echo "  (got data!)"
    else
        echo "  (no data)"
    fi
done
echo "=== Done ==="
