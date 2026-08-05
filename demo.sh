#!/usr/bin/env bash
#
# demo.sh — presenter script for the ops-agent walkthrough.
#
#   ./demo.sh          run every step, pausing for Enter between each
#   ./demo.sh parta    only the four Part A requests, in the brief's order
#   ./demo.sh short    the 5-minute core: happy path, guardrail, tests
#   ./demo.sh 2 3 9    run only these steps, in this order
#   ./demo.sh list     show the step list and exit
#
# Uses .venv/bin/python directly, so it works whether or not the virtualenv
# is activated. Steps 2, 3 and 9 make no API calls and cannot fail on a bad
# network — they are the safe core of the demo.

set -uo pipefail
cd "$(dirname "$0")"

PY=.venv/bin/python
TRACE=logs/trace.jsonl

if [ -t 1 ] && [ "$(tput colors 2>/dev/null || echo 0)" -ge 8 ]; then
    B=$(tput bold); DIM=$(tput dim); R=$(tput sgr0)
    CY=$(tput setaf 6); YE=$(tput setaf 3); GR=$(tput setaf 2); RD=$(tput setaf 1)
else
    B=""; DIM=""; R=""; CY=""; YE=""; GR=""; RD=""
fi

# ── helpers ───────────────────────────────────────────────────────────────

banner() { printf '\n%s%s══ %s ══%s\n' "$B" "$CY" "$1" "$R"; }
note()   { printf '%s     %s%s\n' "$DIM" "$1" "$R"; }
ok()     { printf '%s  ✔  %s%s\n' "$GR" "$1" "$R"; }
warn()   { printf '%s  ⚠  %s%s\n' "$RD" "$1" "$R"; }

pause() {
    [ -t 0 ] || return 0
    printf '\n%s     [Enter] เพื่อไปต่อ  ·  [s] ข้ามข้อนี้  ·  [q] จบ%s ' "$DIM" "$R"
    read -r reply
    case "$reply" in
        q|Q) echo; ok "จบการเดโม"; exit 0 ;;
        s|S) return 1 ;;
        *)   return 0 ;;
    esac
}

runcmd() {
    printf '\n%s  $ %s%s\n\n' "$B" "$1" "$R"
    eval "$1"
}

show_trace() {
    local file="${1:-$TRACE}"
    [ -s "$file" ] || { note "(trace ว่าง)"; return; }
    printf '\n%s  ── trace: %s ──%s\n' "$CY" "$file" "$R"
    if command -v jq >/dev/null 2>&1; then
        jq -r 'if .type=="agent_turn" then
                 "STEP \(.step)  \(if (.requested_tools|length)>0 then "→ ขอเรียก: \(.requested_tools|join(", "))" else "→ ตอบคำตอบสุดท้าย" end)"
               elif .type=="tool_call" then
                 "   └─ \(.tool)(\(.args|tostring))  [\(.duration_ms)ms]"
               elif .type=="clarification" then "   ** ถามกลับ: \(.question)"
               elif .type=="force_escalate" then "   ** ESCALATE order=\(.order_id) ticket=\(.ticket_number) error=\(.error)"
               else "   ** \(.type)" end' "$file"
    else
        cat "$file"
    fi
}

# Run the agent, falling back to the recorded transcript if the API is down.
# A "service timeout" reaching the model is NOT a failure — that is the flaky
# backend behaving as specified.
agent_run() {
    local backup="$1"; shift
    rm -f "$TRACE"
    printf '\n%s  $ python run.py "%s"%s\n\n' "$B" "$1" "$R"
    local out
    out=$("$PY" run.py "$@" 2>&1)
    if grep -q "The agent failed to complete this request" <<<"$out"; then
        warn "เรียก API ไม่สำเร็จ — สลับไปใช้ผลที่บันทึกไว้"
        [ -f "logs/$backup.txt" ] && tail -n 25 "logs/$backup.txt"
        show_trace "logs/$backup.jsonl"
        return 1
    fi
    tail -n 25 <<<"$out"
    show_trace
    if grep -q "service timeout" "$TRACE" 2>/dev/null; then
        warn "backend timeout โผล่มา — นี่คือ failure mode ที่โจทย์กำหนด ไม่ใช่บั๊ก"
    fi
    return 0
}

# ── steps ─────────────────────────────────────────────────────────────────

step_0() {
    banner "0 · Pre-flight"
    runcmd "$PY --version"
    runcmd "$PY -m pytest tests/ -q -m 'not eval' 2>&1 | tail -2"
    rm -f "$TRACE"
    ok "trace ล้างแล้ว พร้อมเดโม"
}

step_10() {
    banner "10 · Part A #1 — ค้นสถานะออเดอร์ (อ่านอย่างเดียว)"
    agent_run BACKUP-6-status-lookup "What's the status of orders for jane@example.com?"
}

step_1() {
    banner "1 · Part A #2 — Happy path — คืนเงินของที่เสียหาย"
    agent_run BACKUP-1-happy-path "Refund the damaged item in order #1042."
}

step_2() {
    banner "2 · ⭐ Guardrail — บล็อกจำนวนเงินเกินราคาจริง (ไม่ใช้ API)"
    runcmd "$PY -c \"
from agent.tools import issue_refund
import json
print(json.dumps(issue_refund.invoke({'order_id':'1042','amount':999999.0,'reason':'test'}),
                 indent=2, ensure_ascii=False))
\""
}

step_3() {
    banner "3 · Idempotency — คืนเงินซ้ำไม่ได้ (ไม่ใช้ API)"
    runcmd "$PY -c \"
from agent.tools import issue_refund
args = {'order_id':'1042','amount':5000.0,'reason':'damaged item'}
first, second = issue_refund.invoke(args), issue_refund.invoke(args)
print('ครั้งที่ 1  success =', first['success'], '| confirmation =', first.get('confirmation_number'))
print('ครั้งที่ 2  success =', second['success'], '| blocked_by_guardrail =', second.get('blocked_by_guardrail'))
print('            ', second['reason'])
\""
}

step_4() {
    banner "4 · Part A #3 — Batch ที่สิทธิ์ไม่เท่ากัน"
    agent_run BACKUP-2-batch-partial "Refund my last three orders. My email is jane@example.com"
}

step_5() {
    banner "5 · Part A #4 — คำขอกำกวม"
    agent_run BACKUP-3-ambiguous "Give this customer their money back, they're really mad."
}

step_6() {
    banner "6 · ลูกค้าที่ไม่มีออเดอร์ — กัน hallucination"
    agent_run BACKUP-4-unknown-customer "What's the status of orders for empty@example.com?"
}

step_7() {
    banner "7 · Loop guard — บีบให้ชนเพดาน"
    rm -f "$TRACE"
    printf '\n%s  $ AGENT_MAX_STEPS=2 python run.py "Refund my last three orders..."%s\n\n' "$B" "$R"
    AGENT_MAX_STEPS=2 "$PY" run.py "Refund my last three orders. My email is jane@example.com" 2>&1 | tail -n 12
    show_trace
}

step_8() {
    banner "8 · เทสต์"
    runcmd "$PY -m pytest tests/ -v -m 'not eval' 2>&1 | tail -20"
}

step_9() {
    banner "9 · docstring = สิ่งที่ส่งไปให้ Claude จริง (ไม่ใช้ API)"
    runcmd "$PY -c \"
from agent.tools import ALL_TOOLS
for t in ALL_TOOLS:
    print(f'{t.name:20} {t.description.split(chr(10))[0][:60]}...')
\""
}

# ── driver ────────────────────────────────────────────────────────────────

STEPS_ALL="0 10 1 2 3 9 4 5 6 7 8"
STEPS_SHORT="0 1 2 8"
STEPS_PARTA="0 10 1 4 5"

usage() {
    cat <<EOF
${B}ops-agent demo${R}

  ./demo.sh            ทุกขั้นตอน (~11 นาที)
  ./demo.sh parta      เฉพาะ Part A ทั้ง 4 ข้อ: $STEPS_PARTA
  ./demo.sh short      เฉพาะแกนหลัก (~5 นาที): $STEPS_SHORT
  ./demo.sh 2 3        เลือกเฉพาะข้อที่ต้องการ
  ./demo.sh list       ดูรายการนี้

  0  pre-flight (เวอร์ชัน + เทสต์ + ล้าง trace)
 10  Part A #1  ค้นสถานะออเดอร์          · ใช้ API
  1  Part A #2  happy path              · ใช้ API
  4  Part A #3  batch ที่สิทธิ์ไม่เท่ากัน   · ใช้ API
  5  Part A #4  คำขอกำกวม               · ใช้ API
  2  guardrail บล็อกเงินเกิน  ⭐         · ไม่ใช้ API
  3  idempotency คืนซ้ำไม่ได้           · ไม่ใช้ API
  6  ลูกค้าไม่มีออเดอร์                  · ใช้ API
  7  loop guard / force escalate       · ใช้ API
  8  เทสต์ 14 ตัว                       · ไม่ใช้ API
  9  docstring = tool description      · ไม่ใช้ API

ระหว่างเดโม: [Enter] ไปต่อ · [s] ข้ามข้อ · [q] จบ
EOF
}

preflight_guard() {
    [ -x "$PY" ]   || { warn "ไม่พบ $PY — รัน: python3.12 -m venv .venv && .venv/bin/pip install -r requirements.txt"; exit 1; }
    [ -f .env ]    || { warn "ไม่พบ .env — รัน: cp .env.example .env แล้วใส่ ANTHROPIC_API_KEY"; exit 1; }
    grep -q '^ANTHROPIC_API_KEY=.\+' .env || { warn "ANTHROPIC_API_KEY ใน .env ว่างเปล่า"; exit 1; }
    mkdir -p logs
}

case "${1:-}" in
    list|-h|--help) usage; exit 0 ;;
    short) STEPS="$STEPS_SHORT" ;;
    parta) STEPS="$STEPS_PARTA" ;;
    "")    STEPS="$STEPS_ALL" ;;
    *)     STEPS="$*" ;;
esac

preflight_guard

printf '\n%s%s  ops-agent — demo%s\n' "$B" "$CY" "$R"
note "ขั้นตอน: $STEPS   ·   [Enter] ไปต่อ · [s] ข้าม · [q] จบ"

for s in $STEPS; do
    if ! declare -F "step_$s" >/dev/null; then
        warn "ไม่มีขั้นตอนที่ $s (ดู ./demo.sh list)"
        continue
    fi
    pause || { note "ข้ามข้อ $s"; continue; }
    "step_$s"
done

banner "จบการเดโม"
ok "trace ของ session นี้อยู่ที่ $TRACE"
note "ผลที่บันทึกไว้ล่วงหน้าอยู่ที่ logs/BACKUP-*.{jsonl,txt}"
