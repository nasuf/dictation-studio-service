#!/usr/bin/env bash
# Refresh the local, no-network grader when the Web scoring code changes. No npm dependencies at runtime.
set -euo pipefail
service="$(cd "$(dirname "$0")/.." && pwd)"
cd "${1:-$service/../dictation-studio-ui}"
./node_modules/.bin/esbuild --bundle --platform=node --target=node22 --format=cjs --charset=utf8 \
    --banner:js="// Generated from Web scoring utilities by scripts/build_history_grader.sh. Do not edit." \
    --outfile="$service/src/insights/history_grader.cjs" <<'JS'
import { readFileSync } from "node:fs";
import { coachEvent } from "./src/utils/coach.ts";
const entries = JSON.parse(readFileSync(0, "utf8"));
const graded = entries.map(({index, transcript, userInput, start, end, language}) => {
  const {score, units, keys, errors, impact, wrongWords, details} = coachEvent(index, {transcript, userInput, start, end, language}, false);
  return {score, units, skills: keys, errors, impact, wrong_words: wrongWords, details};
});
process.stdout.write(JSON.stringify(graded));
JS
# The German, Spanish and French word lists, for picking exercises (insights/european_cues.py)
node --experimental-strip-types --no-warnings --input-type=module \
    -e 'import { europeanCues } from "./src/utils/europeanLanguages.ts"; console.log(JSON.stringify(europeanCues(), null, 1));' \
    > "$service/src/insights/european_cues.json"
