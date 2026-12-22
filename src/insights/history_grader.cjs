// Generated from Web scoring utilities by scripts/build_history_grader.sh. Do not edit.

// <stdin>
var import_node_fs = require("node:fs");

// src/utils/englishNumbers.ts
var ONES = [
  "zero",
  "one",
  "two",
  "three",
  "four",
  "five",
  "six",
  "seven",
  "eight",
  "nine",
  "ten",
  "eleven",
  "twelve",
  "thirteen",
  "fourteen",
  "fifteen",
  "sixteen",
  "seventeen",
  "eighteen",
  "nineteen"
];
var TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"];
var SCALES = ["", "thousand", "million", "billion"];
var ORDINALS = [
  "zeroth",
  "first",
  "second",
  "third",
  "fourth",
  "fifth",
  "sixth",
  "seventh",
  "eighth",
  "ninth",
  "tenth",
  "eleventh",
  "twelfth",
  "thirteenth",
  "fourteenth",
  "fifteenth",
  "sixteenth",
  "seventeenth",
  "eighteenth",
  "nineteenth"
];
var currency = /* @__PURE__ */ new Map([["$", "dollar"], ["£", "pound"], ["€", "euro"]]);
var scales = /* @__PURE__ */ new Set(["hundred", ...SCALES.slice(1)]);
var small = /* @__PURE__ */ new Set([...ONES.slice(1), ...TENS.slice(2)]);
var plurals = TENS.map((s) => s.slice(0, -1) + "ies");
var numeric = /* @__PURE__ */ new Set([
  ...ONES,
  ...small,
  ...scales,
  ...ORDINALS,
  ...plurals.slice(2),
  ...ORDINALS.slice(3).map((term) => term + "s"),
  ...TENS.slice(2).flatMap((term) => [term.slice(0, -1) + "ieth", term.slice(0, -1) + "ieths"]),
  "half",
  "halves",
  "quarter",
  "quarters",
  "hundredth"
]);
var unitWords = /* @__PURE__ */ new Set([
  "point",
  "minus",
  "plus",
  "negative",
  "percent",
  "dollar",
  "dollars",
  "pound",
  "pounds",
  "euro",
  "euros",
  "cent",
  "cents",
  "kg",
  "g",
  "lb",
  "lbs",
  "cm",
  "mm",
  "km",
  "mph",
  "ft",
  "m",
  "kilo",
  "kilos",
  "year",
  "years",
  "hour",
  "hours",
  "day",
  "days",
  "minute",
  "minutes",
  "second",
  "seconds",
  "liters",
  "litres",
  "feet",
  "miles",
  "degrees",
  "degree"
]);
var sizeUnits = /* @__PURE__ */ new Map([
  ["kg", "kilogram"],
  ["g", "gram"],
  ["km", "kilometer"],
  ["cm", "centimeter"],
  ["mm", "millimeter"],
  ["°", "degree"]
]);
function cardinal(n) {
  if (n < 20) return [ONES[n]];
  if (n < 100) return [TENS[Math.floor(n / 10)], ...n % 10 ? [ONES[n % 10]] : []];
  if (n < 1e3) return [ONES[Math.floor(n / 100)], "hundred", ...n % 100 ? cardinal(n % 100) : []];
  const words = [];
  for (let scale = 0; n; scale++, n = Math.floor(n / 1e3)) {
    const group = n % 1e3;
    if (group) words.unshift(...cardinal(group), ...scale ? [SCALES[scale]] : []);
  }
  return words;
}
function ordinal(n) {
  if (n < 20) return [ORDINALS[n]];
  if (n === 100) return ["one", "hundredth"];
  const tens = TENS[Math.floor(n / 10)];
  return n % 10 ? [tens, ORDINALS[n % 10]] : [tens.slice(0, -1) + "ieth"];
}
function ordinalSuffix(n) {
  if (n % 100 >= 11 && n % 100 <= 13) return "th";
  return ["th", "st", "nd", "rd"][n % 10] ?? "th";
}
function numericKeys(part) {
  if (part === "%") return ["percent"];
  if (part === "+") return ["plus"];
  if (part === "−") return ["minus"];
  if (part === "°") return ["degrees"];
  if (!/\d/.test(part)) return;
  const text = part.replace(/^['"“([]+|[.,!?;:'"”\])]+$/g, "").replace(/⁄/g, "/");
  const sum = /^(0|[1-9]\d{0,8})\+(0|[1-9]\d{0,8})$/.exec(text);
  if (sum) return [...cardinal(Number(sum[1])), "plus", ...cardinal(Number(sum[2]))];
  const rank = /^([1-9]\d?|100)(st|nd|rd|th)$/.exec(text);
  if (rank && rank[2] === ordinalSuffix(+rank[1])) return ordinal(+rank[1]);
  const decade = /^([2-9])0'?s$/.exec(text);
  if (decade) return [plurals[+decade[1]]];
  const fraction = /^([1-9]\d?)\/([1-9]\d?)(?:(st|nd|rd|th)s?)?$/.exec(text);
  if (fraction) {
    const [, top, bottom, suffix] = fraction;
    const n = Number(top), d = Number(bottom);
    if (d <= 1 || suffix && suffix !== ordinalSuffix(d)) return [text];
    const denominator = d === 2 ? [n === 1 ? "half" : "halves"] : d === 4 ? ["quarter"] : ordinal(d);
    if (n !== 1 && d !== 2) denominator[denominator.length - 1] += "s";
    return [...cardinal(n), ...denominator];
  }
  const measured = /^([+−-]?(?:[0-9,.]+))(kg|g|km|cm|mm|°)$/.exec(text);
  if (measured) {
    const keys = numericKeys(measured[1]);
    if (keys) return [...keys, sizeUnits.get(measured[2]) + (measured[1] === "1" ? "" : "s")];
  }
  const quantity = /^([+−-]?)([$£€]?)(0|[1-9]\d{0,11}|[1-9]\d{0,2}(?:,\d{3}){1,3})?(?:\.(\d{1,12}))?(%?)$/.exec(text);
  if (!quantity) return /^[+−$£€.,:/%\d-]+$/.test(text) || /^\d+\.\d+\p{L}+$/u.test(text) ? [text] : void 0;
  const [, sign, symbol, integer, decimals, percent] = quantity;
  if (symbol && percent) return [text];
  const number = Number((integer || "0").replace(/,/g, ""));
  const words = cardinal(number);
  if (sign) words.unshift(sign === "+" ? "plus" : "minus");
  if (decimals) words.push("point", ...Array.from(decimals, (digit) => ONES[+digit]));
  if (percent) words.push("percent");
  const money = currency.get(symbol);
  if (money) words.push(number === 1 && !decimals ? money : money + "s");
  return words;
}
function smallNumberKeys(word) {
  const rank = /^(\d+)(?:st|nd|rd|th)$/.exec(word);
  if (rank && +rank[1] > 0 && +rank[1] <= 10) return ordinal(+rank[1]);
  if (/^(0|[1-9]\d?|100|1000)$/.test(word)) return cardinal(+word);
  return [word];
}
function normalizeSpokenNumbers(units, tokens) {
  const result = [];
  for (let i = 0; i < units.length; i++) {
    const unit = units[i], prev = units[i - 1], next = units[i + 1];
    const { key, token } = unit;
    const nextKey = next?.key;
    if (prev && prev.token !== token && /^\d(?:[\d,]*\d)?$/.test(tokens[prev.token]) && /^\d/.test(tokens[token])) {
      result.push({ key: "separate:" + key, token });
      continue;
    }
    if (prev && numericWord(prev.key) && sizeUnits.has(key)) {
      const singular = prev.key === "one" && !numericWord(units[i - 2]?.key) && units[i - 2]?.key !== "point";
      result.push({ key: sizeUnits.get(key) + (singular ? "" : "s"), token });
      continue;
    }
    if (key === "hundred" && !numericWord(prev?.key) && prev?.key !== "a" && !/\d/.test(tokens[token])) {
      result.push({ key: "one", token });
    }
    if (key === "a" && (scales.has(nextKey) || nextKey === "half" || nextKey === "quarter" || nextKey === "third")) {
      result.push({ key: "one", token });
      continue;
    }
    if (key === "and" && scales.has(prev?.key) && small.has(nextKey) && (!scales.has(units[i + 2]?.key) || prev.key === "hundred" && SCALES.includes(units[i + 2].key)) && !/\d|[,;:]$/.test(tokens[prev.token]) && !/\d/.test(tokens[next.token])) continue;
    const head = key === "twenty" ? 20 : ONES.indexOf(key);
    if (head >= 10 && next && prev?.key !== "point" && !/\d|[,;:]$/.test(tokens[token]) && !/\d/.test(tokens[next.token])) {
      if (nextKey === "hundred") {
        const words = cardinal(head * 100);
        result.push(...words.map((word, j) => ({ key: word, token: j === words.length - 1 ? next.token : token })));
        i++;
        continue;
      }
      if (head >= 11 && (TENS.includes(nextKey) || ONES.indexOf(nextKey) >= 10)) {
        result.push(...cardinal(head * 100).map((word) => ({ key: word, token })));
        continue;
      }
    }
    if (!currency.has(tokens[token][0]) && prev?.token === token && scales.has(prev.key) && (key === "pound" || key === "dollar" || key === "euro")) {
      result.push({ key: key + "s", token });
      continue;
    }
    result.push(unit);
  }
  return result;
}
function numericWord(key) {
  return !!key && (numeric.has(key) || key.startsWith("separate:") || /\d/.test(key));
}
function changesMeaning(words, i) {
  const key = words[i];
  if (["not", "no", "never"].includes(key)) return true;
  const adjacentNumber = numericWord(words[i - 1]) || numericWord(words[i + 1]);
  if (key === "and") return numericWord(words[i - 1]) && numericWord(words[i + 1]);
  if (unitWords.has(key) || /^(?:kilo|centi|milli)?(?:metre|meter|gram)s?$/.test(key)) return adjacentNumber;
  return numericWord(key);
}

// src/utils/grading.ts
var CJK = /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}]/u;
var SYLLABIC = /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Hangul}]/u;
var CONTRACTIONS = {
  "can't": "can not",
  cannot: "can not",
  "won't": "will not",
  "shan't": "shall not",
  "let's": "let us"
};
var IS_CONTRACTED = /* @__PURE__ */ new Set(["it", "he", "she", "that", "there", "here", "what", "where", "who", "how"]);
var SUFFIXES = [
  ["n't", " not"],
  ["'re", " are"],
  ["'ve", " have"],
  ["'ll", " will"],
  ["'m", " am"]
];
var expandContraction = (word) => {
  if (Object.prototype.hasOwnProperty.call(CONTRACTIONS, word)) return CONTRACTIONS[word];
  if (word.endsWith("'d") && word.length > 2) return word.slice(0, -2) + " @d";
  for (const [suffix, expansion] of SUFFIXES) {
    if (word.endsWith(suffix) && word.length > suffix.length) {
      const root = word.slice(0, -suffix.length);
      return (suffix === "'ve" ? expandContraction(root) : root) + expansion;
    }
  }
  if (word.endsWith("'s") && IS_CONTRACTED.has(word.slice(0, -2))) return `${word.slice(0, -2)} @s`;
  return word;
};
var PARTICIPLES = new Set("arisen been become begun bitten blown broken brought built bought caught chosen come cost cut dealt done drawn driven drunk eaten fallen felt found flown forgotten forgiven frozen given gone got gotten grown had heard held hidden hit hurt kept known laid led left lent let lost made meant met paid put read ridden risen run said seen sent set shown shut slept sold spoken spent stood stolen struck swum taken taught thought told understood worn won written".split(" "));
var BASE_OR_PARTICIPLE = new Set("become come cost cut hit hurt let put read run set shut".split(" "));
var INTERVENING = /* @__PURE__ */ new Set(["already", "always", "ever", "finally", "just", "never", "not", "once", "only", "really", "recently", "still", "yet"]);
function resolveAuxiliaries(units, tokens) {
  const resolved = [];
  units.forEach((unit, i) => {
    resolved.push(unit);
    const nounS = unit.key !== "@s" && unit.key.endsWith("s") && /^[a-z]+'s[.!?,]?$/i.test(tokens[unit.token]);
    if (unit.key !== "@d" && unit.key !== "@s" && !nounS) return;
    let j = i + 1;
    while (j < units.length && (INTERVENING.has(units[j].key) || units[j].key.endsWith("ly"))) j++;
    const next = units[j]?.key ?? "";
    const participle = PARTICIPLES.has(next) || /^.{2,}ed$/.test(next);
    if (nounS) {
      if (!["a", "an", "the", "been", "here", "there"].includes(next)) return;
      unit.key = unit.key.slice(0, -1);
      resolved.push({ token: unit.token, key: next === "been" ? "has" : "is" });
    } else if (unit.key === "@d") {
      unit.key = BASE_OR_PARTICIPLE.has(next) ? "@had/would" : participle || next === "better" ? "had" : "would";
    } else {
      unit.key = next === "been" || next === "had" ? "has" : participle ? "@is/has" : "is";
    }
  });
  return resolved;
}
var alternative = (key, other) => key === "@is/has" && (other === "is" || other === "has") || key === "@had/would" && (other === "had" || other === "would");
var sameUnit = (a, b) => a === b || alternative(a, b) || alternative(b, a);
var unitKeys = (token, english) => {
  if (english) {
    const number = numericKeys(token.toLowerCase());
    if (number) return number;
  }
  const keys = [];
  for (const part of token.toLowerCase().split(/[-‐‑–—/]+/)) {
    if (english && part !== token.toLowerCase()) {
      const number = numericKeys(part);
      if (number) {
        keys.push(...number);
        continue;
      }
    }
    const word = part.replace(/[^\p{L}\p{N}\p{M}']/gu, "").replace(/^'+|'+$/g, "");
    if (!word) continue;
    if (SYLLABIC.test(word)) {
      for (const piece of word.match(/[^\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Hangul}]+|./gsu)) {
        if (SYLLABIC.test(piece)) keys.push(piece);
        else keys.push(...unitKeys(piece, false));
      }
      continue;
    }
    const plain = word.normalize("NFD").replace(/\p{M}/gu, "");
    for (const expanded of expandContraction(plain).split(" ")) {
      const bare = expanded.replace(/'/g, "");
      if (bare) keys.push(...smallNumberKeys(bare));
    }
  }
  return keys;
};
var tokenize = (text) => {
  const english = !SYLLABIC.test(text);
  const tokens = [];
  const units = [];
  const add = (token) => {
    const index = tokens.push(token) - 1;
    for (const key of unitKeys(token, english)) units.push({ key, token: index });
  };
  const prepared = text.normalize("NFKC").replace(/[’‘`´ʼ]/g, "'");
  for (const chunk of prepared.split(/\s+/).filter(Boolean)) {
    if (CJK.test(chunk)) chunk.match(/[\p{Script=Latin}\p{N}'-]+|./gsu).forEach(add);
    else add(chunk);
  }
  const resolved = resolveAuxiliaries(units, tokens);
  return { tokens, units: english ? normalizeSpokenNumbers(resolved, tokens) : resolved };
};
var editDistance = (a, b) => {
  let previous = Array.from({ length: b.length + 1 }, (_, j) => j);
  for (let i = 1; i <= a.length; i++) {
    const current = [i];
    for (let j = 1; j <= b.length; j++) {
      current[j] = Math.min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1));
    }
    previous = current;
  }
  return previous[b.length];
};
var CALENDAR = new Set("monday tuesday wednesday thursday friday saturday sunday january february march april may june july august september october november december yesterday today tomorrow".split(" "));
var isNear = (a, b) => {
  if (a === b || numericWord(a) && numericWord(b) || CALENDAR.has(a) && CALENDAR.has(b)) return false;
  if (a.startsWith("increas") && b.startsWith("decreas") || a.startsWith("decreas") && b.startsWith("increas")) return false;
  if (SYLLABIC.test(a) || SYLLABIC.test(b)) return false;
  const x = Array.from(a);
  const y = Array.from(b);
  const longest = Math.max(x.length, y.length);
  if (longest <= 3) return Math.min(x.length, y.length) >= 2 && (a.startsWith(b) || b.startsWith(a));
  if (Math.min(x.length, y.length) / longest < 0.6) return false;
  return 1 - editDistance(x, y) / longest >= 0.6;
};
var NEAR_COST = 0.5;
var align = (expected, actual) => {
  const n = expected.length;
  const m = actual.length;
  const cost = Array.from({ length: n + 1 }, (_, i2) => {
    const row = new Array(m + 1).fill(0);
    row[0] = i2;
    return row;
  });
  for (let j2 = 0; j2 <= m; j2++) cost[0][j2] = j2;
  const substitution = (i2, j2) => sameUnit(expected[i2], actual[j2]) ? 0 : isNear(expected[i2], actual[j2]) ? NEAR_COST : 1;
  for (let i2 = 1; i2 <= n; i2++) {
    for (let j2 = 1; j2 <= m; j2++) {
      cost[i2][j2] = Math.min(
        cost[i2 - 1][j2 - 1] + substitution(i2 - 1, j2 - 1),
        cost[i2 - 1][j2] + 1,
        cost[i2][j2 - 1] + 1
      );
    }
  }
  const expectedStatus = new Array(n).fill("missing");
  const actualStatus = new Array(m).fill("extra");
  const pairs = [];
  let i = n;
  let j = m;
  while (i > 0 || j > 0) {
    if (i > 0 && j > 0) {
      const step = substitution(i - 1, j - 1);
      if (cost[i][j] === cost[i - 1][j - 1] + step) {
        pairs.push({ expected: i - 1, actual: j - 1, kind: step === 0 ? "correct" : step < 1 ? "near" : "replacement" });
        if (step < 1) {
          const status = step === 0 ? "correct" : "near";
          expectedStatus[i - 1] = status;
          actualStatus[j - 1] = status;
        }
        i--;
        j--;
        continue;
      }
    }
    if (i > 0 && cost[i][j] === cost[i - 1][j] + 1) pairs.push({ expected: --i, kind: "missing" });
    else pairs.push({ actual: --j, kind: "extra" });
  }
  return { expectedStatus, actualStatus, pairs: pairs.reverse() };
};
function collectEdits(expected, actual, pairs) {
  const edits = [];
  const actualKeys = actual.units.map((unit) => unit.key);
  let insertions = 0;
  let group;
  let changed = false;
  const finish = () => {
    if (!group || !changed) return;
    if (!group.expected.length) group.kind = "extra";
    else if (!group.actual.length) group.kind = "missing";
    edits.push(group);
  };
  for (const pair of pairs) {
    const a = pair.expected === void 0 ? void 0 : expected.units[pair.expected].token;
    const b = pair.actual === void 0 ? void 0 : actual.units[pair.actual].token;
    if (pair.kind === "extra" && pair.actual !== void 0) {
      const i = pair.actual;
      const repeated = actualKeys[i] === actualKeys[i - 1] || actualKeys[i] === actualKeys[i + 1];
      if (repeated && !changesMeaning(actualKeys, i)) continue;
      insertions++;
    }
    if (!group || (a === void 0 || !group.expected.includes(a)) && (b === void 0 || !group.actual.includes(b))) {
      finish();
      group = { expected: [], actual: [], kind: "near" };
      changed = false;
    }
    if (a !== void 0 && !group.expected.includes(a)) group.expected.push(a);
    if (b !== void 0 && !group.actual.includes(b)) group.actual.push(b);
    if (pair.kind !== "correct") {
      changed = true;
      if (pair.kind !== "near") group.kind = "replacement";
    }
  }
  finish();
  return { edits, insertions };
}
var tokenResults = (tokens, units, statuses, wrong) => {
  const perToken = tokens.map(() => []);
  units.forEach((unit, index) => perToken[unit.token].push(statuses[index]));
  return tokens.map((word, index) => {
    const list = perToken[index];
    const status = list.every((s) => s === "correct") ? "correct" : list.every((s) => s === wrong) ? wrong : "near";
    return { word, status, isCorrect: status === "correct" };
  });
};
var gradeAnswer = (input, transcript) => {
  const expected = tokenize(transcript);
  const actual = tokenize(input);
  const { expectedStatus, actualStatus, pairs } = align(
    expected.units.map((u) => u.key),
    actual.units.map((u) => u.key)
  );
  const { edits, insertions } = collectEdits(expected, actual, pairs);
  const credit = expectedStatus.reduce((sum, s) => sum + (s === "correct" ? 1 : s === "near" ? 0.5 : 0), 0);
  return {
    edits,
    transcriptResult: tokenResults(expected.tokens, expected.units, expectedStatus, "missing"),
    originalInputResult: tokenResults(actual.tokens, actual.units, actualStatus, "extra"),
    completionPercentage: expected.units.length ? Math.max(0, credit - insertions) / expected.units.length * 100 : 100,
    units: expected.units.length
  };
};

// src/utils/weakPoints.ts
var FUNCTION_WORDS = new Set("a an the to of in on at for from with by as into onto about than and or but so if is am are was were be been being do does did have has had will would can could shall should may might must it its he him his she her they them their we us our you your i me my this that these those there".split(" "));
var ENDING = /(?:ies|es|s|ed|ing)$/;
var CONTRACTION = /(?:n't|'re|'ve|'ll|'m|'d|'s)$/;
var ROLE_WORDS = new Set("i me my we us our they them their you your he him his she her it its".split(" "));
var MODALS = new Set("may might must could should would can will shall".split(" "));
var FAST_WPM = 180;
var clean = (word) => word.normalize("NFKC").toLowerCase().replace(/[’‘`´ʼ]/g, "'").replace(/^[^\p{L}\p{N}$€£¥%+−-]+|[^\p{L}\p{N}\p{M}%°]+$/gu, "");
var latin = (word) => /^[a-z][a-z'-]*$/.test(word);
var CUES = [
  ["negation", new Set("no not never neither nor none nobody nothing nowhere cannot without hardly rarely".split(" "))],
  ["time", new Set("monday tuesday wednesday thursday friday saturday sunday january february march april june july august september october november december yesterday today tomorrow tonight noon midnight morning afternoon evening weekend weekly monthly annually early late earlier later soon now then already".split(" "))],
  ["direction", new Set("up down north south east west above below rise rises rose risen rising fall falls fell fallen falling increase increased increases increasing decrease decreased decreases decreasing gain gained lose lost accept accepted reject rejected approve approved deny denied allow allowed forbid forbidden win won higher lower more less fewer ahead behind".split(" "))],
  ["degree", new Set("only all every always almost nearly completely exactly approximately entirely most least many few several some much enough extremely probably certainly possibly definitely barely".split(" "))],
  ["relations", new Set("because therefore although though despite however unless until before after while whereas instead except otherwise either whether since during between".split(" "))]
];
var EAST_ASIAN_CUES = [
  ["negation", /ない|なかった|ません|ずに|なくて|不是|没有|沒有|从未|從未|[不没沒無无未别別]|않|없|못|아니/gu],
  ["time", /[昨今明前后後翌]天|[昨今明翌]日|明後日|午前|午後|先週|来週|明年|去年|[年月時时秒]|어제|오늘|내일|오전|오후/gu],
  ["numbers", /[〇零一二两兩三四五六七八九十百千万萬億亿兆半]+|[0-9]+/gu],
  ["direction", /増加|增加|減少|减少|上昇|上升|下降|下落|増え|減っ|증가|감소|상승|하락/gu],
  ["degree", /只有|仅仅|僅僅|非常|大約|大约|ほとんど|だけ|すべて|少し|모두|거의|매우/gu],
  ["relations", /但是|因为|因為|所以|如果|除非|然而|之前|之后|之後|しかし|だから|けれど|ながら|하지만|그래서|때문/gu]
];
function meaningCues(tokens) {
  const tags = /* @__PURE__ */ new Map();
  tokens.forEach(({ word }, i) => {
    const form = clean(word);
    if (numericWord(form) || /[%$£€¥°]/.test(form) || form.split("-").some((part) => numericWord(part))) {
      tags.set(i, "numbers");
    } else if (form === "안") tags.set(i, "negation");
    else if (form === "may" && word.startsWith("May") && (i > 0 || /\d/.test(tokens[i + 1]?.word ?? ""))) tags.set(i, "time");
    else if (form.includes("n't")) tags.set(i, "negation");
    else {
      const cue = CUES.find(([, words]) => words.has(form));
      if (cue) tags.set(i, cue[0]);
      else if (i > 0 && !FUNCTION_WORDS.has(form) && !CONTRACTION.test(form) && /^[A-Z][A-Za-z]+$/.test(word.replace(/[.,!?]$/, ""))) {
        tags.set(i, "entities");
      }
    }
  });
  const text = tokens.map((token) => token.word).join("");
  if (/[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Hangul}]/u.test(text)) {
    const offsets = tokens.flatMap(({ word }, i) => Array(word.length).fill(i));
    for (const [key, pattern] of EAST_ASIAN_CUES) {
      for (const match of text.matchAll(pattern)) {
        const start = match.index;
        for (let i = start; i < start + match[0].length; i++) tags.set(offsets[i], key);
      }
    }
  }
  return tags;
}
function sameStem(a, b) {
  if (a === b || !latin(a) || !latin(b)) return false;
  const [long, short] = a.length > b.length ? [a, b] : [b, a];
  return short.length >= 2 && (long.replace(ENDING, "") === short || long.replace(/(?:d|s)$/, "") === short || long.replace(/ies$/, "y") === short || long.replace(/ing$/, "e") === short || long.replace(/([a-z])\1(?:ing|ed)$/, "$1") === short);
}
function category(word, typed, kind) {
  if (!latin(word)) return null;
  if (CONTRACTION.test(word)) return "contractions";
  if (FUNCTION_WORDS.has(word)) return "functionWords";
  if (typed && sameStem(word, typed)) return "wordEndings";
  if (kind === "near") return "nearMisses";
  return word.replace(/['-]/g, "").length >= 8 ? "longWords" : null;
}
function fastSpeech(sentence) {
  const seconds = sentence.end - sentence.start;
  const size = sentence.transcript.match(/[A-Za-z0-9]+(?:['’-][A-Za-z0-9]+)*/g)?.length ?? 0;
  return seconds >= 0.5 && size >= 4 && size / seconds * 60 >= FAST_WPM;
}
function inspect(sentence, grade, answered) {
  const reference = meaningCues(grade.transcriptResult);
  const response = meaningCues(grade.originalInputResult);
  const opportunities = new Set(reference.values());
  grade.transcriptResult.forEach(({ word }) => {
    const form = clean(word);
    if (!latin(form)) return;
    if (FUNCTION_WORDS.has(form)) opportunities.add("functionWords");
    if (ROLE_WORDS.has(form)) opportunities.add("relations");
    if (MODALS.has(form)) opportunities.add("degree");
    if (CONTRACTION.test(form)) opportunities.add("contractions");
    if (form.length >= 4) opportunities.add("nearMisses");
    if (form.length >= 8) opportunities.add("longWords");
    if (form.length >= 4 && ENDING.test(form) && !/(?:ss|us|is)$/.test(form)) opportunities.add("wordEndings");
  });
  const quick = fastSpeech(sentence);
  if (quick) opportunities.add("fastSentences");
  const errors = /* @__PURE__ */ new Set();
  const words = [];
  const phrase = (tokens, indexes) => indexes.map((index) => clean(tokens[index].word)).filter(Boolean).join(" ");
  if (answered) {
    for (const edit of grade.edits) {
      const expected = phrase(grade.transcriptResult, edit.expected);
      const typed = phrase(grade.originalInputResult, edit.actual) || void 0;
      const word = expected || typed;
      if (!word) continue;
      const cues = [
        ...edit.expected.map((index) => reference.get(index)),
        ...edit.actual.map((index) => response.get(index))
      ];
      const contrast = typed && expected !== typed && ROLE_WORDS.has(expected) && ROLE_WORDS.has(typed) ? "relations" : typed && expected !== typed && MODALS.has(expected) && MODALS.has(typed) ? "degree" : null;
      const cue = cues.find((key2) => key2 === "negation") ?? cues.find(Boolean) ?? contrast;
      const key = cue ?? category(word, typed, edit.kind);
      const kind = cue && edit.kind === "near" ? "replacement" : edit.kind;
      words.push({ word, typed, key, kind, missed: kind === "missing", impact: !!cue });
      if (key) errors.add(key);
    }
  }
  const fast = answered && quick && grade.completionPercentage < 80;
  if (fast) errors.add("fastSentences");
  for (const key of errors) opportunities.add(key);
  const score = grade.edits.length ? Math.min(99, Math.round(grade.completionPercentage)) : Math.round(grade.completionPercentage);
  return {
    diagnosis: { score, words, fast },
    skills: { keys: [...opportunities], errors: [...errors], impact: words.some((word) => word.impact) }
  };
}
var sentenceSkills = (sentence) => {
  const typed = sentence.userInput?.trim();
  return inspect(sentence, gradeAnswer(typed || "", sentence.transcript), !!typed).skills;
};

// src/utils/coach.ts
function measurementId() {
  if (typeof crypto.randomUUID === "function") return crypto.randomUUID();
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
}
function wordContrasts(grade) {
  const phrase = (tokens, indexes) => {
    if (!indexes.length || indexes.length > 4) return "";
    const parts = indexes.map((i) => tokens[i].word.normalize("NFKC").replace(/[’‘]/g, "'").replace(/^[^\p{L}\p{N}]+|[^\p{L}\p{N}]+$/gu, "").toLowerCase()).filter(Boolean);
    const text = parts.join(parts.some((p) => /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}]/u.test(p)) ? "" : " ");
    return text.length <= 56 && !/[@:/]/.test(text) ? text : "";
  };
  const words = /* @__PURE__ */ new Map();
  for (const edit of grade.edits) {
    const word = phrase(grade.transcriptResult, edit.expected);
    const typed = phrase(grade.originalInputResult, edit.actual);
    if (!word || words.has(word) || word === typed) continue;
    words.set(word, typed ? { word, typed } : { word });
    if (words.size === 10) break;
  }
  return [...words.values()];
}
var coachEvent = (index, sentence, review) => {
  const grade = gradeAnswer(sentence.userInput ?? "", sentence.transcript);
  return {
    id: measurementId(),
    index,
    score: Math.min(grade.edits.length ? 99 : 100, Math.round(grade.completionPercentage)),
    units: Math.max(1, grade.units),
    review,
    wrongWords: wordContrasts(grade),
    ...sentenceSkills(sentence)
  };
};

// <stdin>
var entries = JSON.parse((0, import_node_fs.readFileSync)(0, "utf8"));
var graded = entries.map(({ index, transcript, userInput, start, end }) => {
  const { score, units, keys, errors, impact, wrongWords } = coachEvent(index, { transcript, userInput, start, end }, false);
  return { score, units, skills: keys, errors, impact, wrong_words: wrongWords };
});
process.stdout.write(JSON.stringify(graded));
