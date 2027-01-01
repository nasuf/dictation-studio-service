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

// src/utils/europeanLanguages.ts
var isEuropean = (language) => language === "de" || language === "es" || language === "fr";
var fold = (word) => word.toLowerCase().normalize("NFD").replace(/\p{M}/gu, "").replace(/ß/g, "ss").replace(/œ/g, "oe").replace(/æ/g, "ae");
var list = (words) => words.split(" ");
var DE_ONES = list("null eins zwei drei vier funf sechs sieben acht neun zehn elf zwolf dreizehn vierzehn funfzehn sechzehn siebzehn achtzehn neunzehn");
var DE_TENS = list("- - zwanzig dreissig vierzig funfzig sechzig siebzig achtzig neunzig");
var ES_ONES = list("cero uno dos tres cuatro cinco seis siete ocho nueve diez once doce trece catorce quince dieciseis diecisiete dieciocho diecinueve veinte veintiuno veintidos veintitres veinticuatro veinticinco veintiseis veintisiete veintiocho veintinueve");
var ES_TENS = list("- - - treinta cuarenta cincuenta sesenta setenta ochenta noventa");
var ES_HUNDREDS = list("- ciento doscientos trescientos cuatrocientos quinientos seiscientos setecientos ochocientos novecientos");
var FR_ONES = list("zero un deux trois quatre cinq six sept huit neuf dix onze douze treize quatorze quinze seize");
var FR_TENS = list("- - vingt trente quarante cinquante soixante");
function deBelowThousand(n) {
  if (n < 20) return DE_ONES[n];
  if (n < 100) return (n % 10 ? (n % 10 === 1 ? "ein" : DE_ONES[n % 10]) + "und" : "") + DE_TENS[Math.floor(n / 10)];
  const head = Math.floor(n / 100);
  return (head === 1 ? "" : DE_ONES[head]) + "hundert" + (n % 100 ? deBelowThousand(n % 100) : "");
}
function esBelowThousand(n) {
  if (n < 30) return [ES_ONES[n]];
  if (n < 100) return [ES_TENS[Math.floor(n / 10)], ...n % 10 ? ["y", ES_ONES[n % 10]] : []];
  if (n === 100) return ["cien"];
  return [ES_HUNDREDS[Math.floor(n / 100)], ...n % 100 ? esBelowThousand(n % 100) : []];
}
function frBelowThousand(n) {
  if (n < 17) return [FR_ONES[n]];
  if (n < 20) return ["dix", FR_ONES[n - 10]];
  if (n < 70) return [FR_TENS[Math.floor(n / 10)], ...n % 10 === 1 ? ["et", "un"] : n % 10 ? [FR_ONES[n % 10]] : []];
  if (n < 80) return ["soixante", ...n === 71 ? ["et"] : [], ...frBelowThousand(n - 60)];
  if (n < 100) return ["quatre", "vingt", ...n > 80 ? frBelowThousand(n - 80) : []];
  return [...n < 200 ? [] : [FR_ONES[Math.floor(n / 100)]], "cent", ...n % 100 ? frBelowThousand(n % 100) : []];
}
function spokenNumber(n, language) {
  const millions = Math.floor(n / 1e6), thousands = Math.floor(n / 1e3) % 1e3, rest = n % 1e3;
  if (language === "de") {
    const words = millions ? [millions === 1 ? "eine" : deBelowThousand(millions), "million"] : [];
    if (thousands || rest || !millions) {
      words.push((thousands ? (thousands === 1 ? "" : deBelowThousand(thousands).replace(/eins$/, "ein")) + "tausend" : "") + (rest || !thousands ? deBelowThousand(rest) : ""));
    }
    return words;
  }
  const below = language === "es" ? esBelowThousand : frBelowThousand;
  return [
    ...millions ? [...millions === 1 ? ["un"] : below(millions), "million"] : [],
    ...thousands ? [...thousands === 1 ? [] : below(thousands), language === "es" ? "mil" : "mille"] : [],
    ...rest || !n ? below(rest) : []
  ];
}
function canonical(word, language) {
  if (/^(?:euros?|dollars?|dolar(?:es)?)$/.test(word)) return word.startsWith("e") ? "euro" : "dollar";
  if (/^(?:millionen|millions|millon|millones)$/.test(word)) return "million";
  if (language === "de") return word.replace(/^ein(?=hundert|tausend)/, "").replace(/(hundert|tausend)und(?=[a-z])/, "$1");
  if (language === "fr") return /^(?:cents|vingts|heures)$/.test(word) ? word.slice(0, -1) : word;
  if (/^veintiuna?$/.test(word)) return "veintiuno";
  return word.replace(/^((?:dosc|tresc|cuatroc|seisc|setec|ochoc|novec)ient|quinient)as$/, "$1os");
}
var ONE = "@1";
var ONE_WORDS = {
  de: new Set(list("eins ein eine einen einem einer")),
  es: new Set(list("un uno una")),
  fr: new Set(list("un une"))
};
var sameNumber = (a, b, language) => a === ONE && ONE_WORDS[language].has(b) || b === ONE && ONE_WORDS[language].has(a);
var POINT = { de: "komma", es: "coma", fr: "virgule" };
var PERCENT = { de: ["prozent"], es: ["por", "ciento"], fr: ["pour", "cent"] };
var MONEY = { "€": "euro", $: "dollar" };
var spoken = (digits, language) => Number(digits) === 1 ? [ONE] : spokenNumber(Number(digits), language);
function frenchOrdinal(n, suffix) {
  if (n === 1) return [/^r?e$/.test(suffix) ? "premiere" : "premier"];
  const words = frBelowThousand(n), last = words.pop();
  return [...words, last === "cinq" ? "cinquieme" : last === "neuf" ? "neuvieme" : last.replace(/e$/, "") + "ieme"];
}
function figureKeys(token, language) {
  const symbol = /^([%€$])[.,!?;:…"'”“»)\]]*$/.exec(token)?.[1];
  if (symbol) return symbol === "%" ? PERCENT[language] : [MONEY[symbol]];
  if (!/\d/.test(token)) return;
  const text = token.toLowerCase().replace(/^["'“„«¿¡([]+|[.,!?;:…"'”“»)\]]+$/g, "");
  const time = /^(\d{1,2})(h|:)(\d{2})?$/.exec(text);
  if (time && +time[1] < 25 && (time[3] || time[2] === "h")) {
    const minutes = +(time[3] ?? 0) ? spokenNumber(+time[3], language) : [];
    if (language === "de") return [...spoken(time[1], language), "uhr", ...minutes];
    if (language === "fr") return [...spoken(time[1], language), "heure", ...minutes];
    return [...spoken(time[1], language), ...minutes.length ? ["y", ...minutes] : []];
  }
  const rank = language === "fr" && /^(\d{1,3})(er|re|ere|ère|e|eme|ème)$/.exec(text);
  if (rank && +rank[1]) return frenchOrdinal(+rank[1], rank[2]);
  const amount = /^([+−-]?)([€$]?)(\d+(?:[.,]\d{3})*)(?:[.,](\d{1,6}))?(%|€|\$)?$/.exec(text);
  if (!amount || amount[3].replace(/\D/g, "").length > 9) return /^[\d.,:/%€$+−-]+$/.test(text) ? [text] : void 0;
  const [, sign, before, whole, decimals, after] = amount;
  const digits = whole.replace(/\D/g, "");
  if (/^0\d/.test(digits)) return [text];
  const year = language === "de" && /^1[1-9]\d\d$/.test(whole);
  const words = year ? [deBelowThousand(+whole.slice(0, 2)) + "hundert" + (+whole.slice(2) ? deBelowThousand(+whole.slice(2)) : "")] : spoken(digits, language);
  if (sign) words.unshift(sign === "+" ? "plus" : language === "fr" ? "moins" : language === "es" ? "menos" : "minus");
  if (decimals) {
    words.push(POINT[language], ...language === "de" || decimals.startsWith("0") || decimals.length > 2 ? Array.from(decimals).flatMap((d) => spokenNumber(+d, language)) : spokenNumber(+decimals, language));
  }
  if (after === "%") words.push(...PERCENT[language]);
  const money = MONEY[before] ?? MONEY[after ?? ""];
  if (money) words.push(money);
  return words;
}
function europeanKeys(token, language) {
  const whole = figureKeys(token, language);
  if (whole) return whole;
  return token.split(/[-‐‑–—/]+/).flatMap((part) => {
    const word = fold(part).replace(/[^\p{L}\p{N}]/gu, "");
    return figureKeys(part, language) ?? (word ? [canonical(word, language)] : []);
  });
}
function groupedFigures(tokens, language) {
  const groups = /* @__PURE__ */ new Map();
  for (let i = 0; i < tokens.length; i++) {
    if (!/^[€$]?[1-9]\d{0,2}$/.test(tokens[i]) || !/^\d{3}(?!\d)/.test(tokens[i + 1] ?? "")) continue;
    let j = i + 1, text = tokens[i];
    while (/^\d{3}(?!\d)/.test(tokens[j] ?? "")) {
      text += tokens[j];
      groups.set(j, "");
      if (!/^\d{3}$/.test(tokens[j++])) break;
    }
    if (figureKeys(text, language)) groups.set(i, text);
    i = j - 1;
  }
  return groups;
}
var NUMBERS = Object.fromEntries(["de", "es", "fr"].map((language) => {
  const words = new Set(Array.from({ length: 101 }, (_, n) => spokenNumber(n, language)).flat());
  ["y", "et", "un", "eins", "uno"].forEach((word) => words.delete(word));
  list("million milliarde milliard mil mille cien ciento hundert tausend " + ES_HUNDREDS.slice(1).join(" ")).forEach((word) => words.add(word));
  return [language, words];
}));
var isNumberWord = (word, language) => /\d|^@1$/.test(word) || NUMBERS[language].has(canonical(word, language)) || language === "de" && /^[a-z]*(?:hundert|tausend)[a-z]*$/.test(word) && !/^(?:jahr|hunderte|tausende)/.test(word);
var WORDS = {
  de: {
    functionWords: "der die das den dem des ein eine einen einem einer eines und oder aber denn dass zu zum zur in im ins an am ans auf aus bei beim mit von vom nach für um über unter vor durch gegen als wie so ist sind war waren bin bist seid sein wird werden wurde wurden hat haben habe hast habt hatte hatten ich du er sie es wir ihr mich dich sich uns euch ihm ihn ihnen mein meine dein deine seine unser da doch mal ja auch",
    roles: "ich du er sie wir ihr mich dich ihn uns euch mir dir ihm ihnen mein dein sein unser",
    modals: "kann kannst können könnt könnte könnten muss musst müssen müsst musste soll sollst sollen sollte sollten darf darfst dürfen dürfte will willst wollen wollte möchte möchten mag",
    negation: "nicht nichts nie niemals kein keine keinen keinem keiner keines niemand weder ohne kaum",
    time: "montag dienstag mittwoch donnerstag freitag samstag sonnabend sonntag januar februar märz april mai juni juli august september oktober november dezember heute gestern morgen vorgestern übermorgen jetzt bald später früher früh spät abend abends nacht nachts mittag nachmittag vormittag mitternacht wochenende täglich wöchentlich jährlich",
    direction: "mehr weniger höher niedriger größer kleiner steigen steigt stieg gestiegen sinken sinkt sank gesunken fallen fällt fiel gefallen zunehmen abnehmen links rechts oben unten norden süden osten westen gewinnen gewonnen verlieren verloren erlaubt verboten",
    degree: "nur alle alles jeder jede jedes immer fast ganz genau ungefähr etwa oft selten manchmal viele wenige sehr ziemlich vielleicht wahrscheinlich",
    relations: "weil deshalb deswegen obwohl trotzdem wenn falls bevor nachdem während sondern außer seit zwischen damit sonst ob",
    contrast: "aber jedoch obwohl trotzdem sondern dagegen allerdings",
    cause: "weil deshalb deswegen darum denn daher",
    condition: "wenn falls sofern"
  },
  es: {
    functionWords: "el la los las un una unos unas y o u e de del a al en con por para que se lo le les me te nos os es son era eran fue fueron ser está están estar ha han he hay había mi mis tu tus su sus este esta esto ese esa eso como pero si muy ya",
    roles: "yo tú él ella usted ustedes nosotros nosotras vosotros ellos ellas me te le les nos os mi tu su nuestro nuestra",
    modals: "puedo puedes puede podemos pueden podría podrían debo debes debe debemos deben debería quiero quieres quiere quieren quisiera",
    negation: "no nunca jamás nada nadie ningún ninguno ninguna tampoco sin ni apenas",
    time: "lunes martes miércoles jueves viernes sábado domingo enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre hoy ayer mañana anoche anteayer ahora luego pronto tarde temprano noche mediodía medianoche madrugada",
    direction: "más menos sube suben subir subió baja bajan bajar bajó aumenta aumentar aumentó disminuye disminuir disminuyó arriba abajo izquierda derecha norte sur oeste mayor menor mejor peor gana ganar ganó pierde perder perdió permitido prohibido",
    degree: "solo solamente todo toda todos todas cada siempre casi exactamente aproximadamente muchos muchas pocos pocas algunos algunas demasiado bastante quizás quizá probablemente",
    relations: "porque aunque entonces embargo mientras cuando hasta desde antes después entre excepto salvo sino además según",
    contrast: "pero aunque embargo sino mientras",
    cause: "porque entonces causa razón",
    condition: "si salvo siempre"
  },
  fr: {
    functionWords: "le la les l un une des du de d au aux et ou à en dans sur sous avec pour par que qu qui se s ce cette ces est sont était être a ont ai as avait je j tu il elle on nous vous ils elles me m te t lui leur y mon ton son ma ta sa mes tes ses notre votre ne n mais si comme très c",
    roles: "je tu il elle on nous vous ils elles me te lui leur leurs mon ton son ma ta sa notre votre nos vos",
    modals: "peux peut pouvons pouvez peuvent pourrait pourrais dois doit devons devez doivent devrait devrais faut faudrait veux veut voulez veulent voudrais voudrait",
    negation: "pas jamais rien aucun aucune sans ni non",
    time: "lundi mardi mercredi jeudi vendredi samedi dimanche janvier février mars avril mai juin juillet août septembre octobre novembre décembre aujourd'hui hier demain maintenant bientôt tard tôt soir matin nuit midi minuit après-midi week-end",
    direction: "plus moins monte monter monté descend descendre baisse baisser baissé augmente augmenter augmenté diminue diminuer haut bas gauche droite nord sud ouest meilleur pire gagne gagner gagné perd perdre perdu permis interdit",
    degree: "seulement tout tous toute toutes chaque toujours presque exactement environ beaucoup peu plusieurs quelques trop assez peut-être probablement souvent",
    relations: "parce car donc quoique malgré pourtant cependant quand lorsque pendant avant après depuis jusqu entre sauf sinon tandis",
    contrast: "mais pourtant cependant malgré quoique tandis",
    cause: "parce car donc puisque",
    condition: "si sinon sauf"
  }
};
var ENDINGS = {
  de: /* @__PURE__ */ new Set(["", ...list("e en er es em n s t st te ten test tet et r m ens est")]),
  es: /* @__PURE__ */ new Set(["", ...list("s es o a os as e en an on ar er ir ado ada ados adas ido ida idos idas aba aban ia ian ando iendo i amos emos imos")]),
  fr: /* @__PURE__ */ new Set(["", ...list("s e es x nt ent er ez ees ais ait aient ant ons r t is it ir")])
};
var INFLECTED = {
  de: /(?:en|er|es|em|te|st|t|e)$/,
  es: /(?:s|n|o|a)$/,
  fr: /(?:s|x|nt|er|ez|ee|ait)$/
};
var folded = (text) => new Set(list(text).map(fold));
var EUROPEAN = Object.fromEntries(Object.keys(WORDS).map((language) => [
  language,
  Object.fromEntries(Object.entries(WORDS[language]).map(([cue, words]) => [cue, folded(words)]))
]));
var isInflected = (word, language) => word.length >= 4 && INFLECTED[language].test(word);
function sameEuropeanStem(a, b, language) {
  let shared = 0;
  while (shared < a.length && a[shared] === b[shared]) shared++;
  for (let stem = shared; a !== b && stem >= Math.max(2, shared - 2); stem--) {
    if (ENDINGS[language].has(a.slice(stem)) && ENDINGS[language].has(b.slice(stem))) return true;
  }
  return false;
}
var SOUNDS = {
  es: [
    [/ch/g, "C"],
    [/h/g, ""],
    [/v/g, "b"],
    [/ll/g, "y"],
    [/qu(?=[ei])/g, "k"],
    [/gu(?=[ei])/g, "G"],
    [/g(?=[ei])/g, "j"],
    [/c(?=[ei])|z/g, "s"],
    [/c/g, "k"],
    [/x/g, "ks"],
    [/^r|(?<=[nls])r/g, "R"],
    [/rr/g, "R"],
    [/y$/, "i"],
    [/([^R])\1+/g, "$1"]
  ],
  de: [
    [/sch/g, "S"],
    [/chs/g, "ks"],
    [/ph|v/g, "f"],
    [/th|dt/g, "t"],
    [/ck|q(?=u)/g, "k"],
    [/tz|ts|c(?=[ei])/g, "z"],
    [/x/g, "ks"],
    [/c(?!h)/g, "k"],
    [/ai|ay|ey/g, "ei"],
    [/aeu|oi|oy/g, "eu"],
    [/ieh|ih|ie/g, "i"],
    [/(?<=[aeiou])h(?![aeiou])/g, ""],
    [/y/g, "u"],
    [/aa/g, "a"],
    [/ee/g, "e"],
    [/oo/g, "o"],
    [/d$/, "t"],
    [/b$/, "p"],
    [/g$/, "k"],
    [/([^aeiou])\1+/g, "$1"]
  ],
  fr: [
    [/ph/g, "f"],
    [/ch/g, "S"],
    [/gn/g, "N"],
    [/h/g, ""],
    [/qu|q/g, "k"],
    [/eau|au/g, "o"],
    [/gu(?=[eiy])/g, "G"],
    [/ge(?=[ao])|g(?=[eiy])/g, "j"],
    [/(?<=[aeiouy])s(?=[aeiouy])/g, "z"],
    [/c(?=[eiy])|ss/g, "s"],
    [/c/g, "k"],
    [/t(?=ion)/g, "s"],
    [/(?:ain|ein|aim|yn|ym|im|in)(?![aeiouy])/g, "I"],
    [/(?:en|em|am|an)(?![aeiouymn])/g, "A"],
    [/(?:on|om)(?![aeiouymnAIO])/g, "O"],
    [/(?:es|[xstdpze])$/, ""],
    [/ai|ei/g, "e"],
    [/oeu/g, "eu"],
    [/y/g, "i"],
    [/(.)\1+/g, "$1"]
  ]
};
var europeanSound = (word, language) => SOUNDS[language].reduce((text, [pattern, by]) => text.replace(pattern, by), fold(word).replace(/[^a-z]/g, ""));
var isElided = (word, language) => language === "fr" && /^(?:[cdjlmnst]|qu|jusqu|lorsqu|puisqu)'\p{L}/u.test(word);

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
var sameUnit = (a, b, european) => a === b || (european ? sameNumber(a, b, european) : alternative(a, b) || alternative(b, a));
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
var tokenize = (text, european) => {
  const english = !SYLLABIC.test(text);
  const tokens = [];
  const units = [];
  const add = (token) => {
    const index = tokens.push(token) - 1;
    for (const key of unitKeys(token, english)) units.push({ key, token: index });
  };
  const prepared = text.normalize("NFKC").replace(/[’‘`´ʼ]/g, "'");
  if (european) {
    const words = prepared.split(/\s+/).filter(Boolean);
    const grouped = groupedFigures(words, european);
    words.forEach((word, token) => {
      for (const key of europeanKeys(grouped.get(token) ?? word, european)) units.push({ key, token });
    });
    return { tokens: words, units };
  }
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
var isNear = (a, b, european) => {
  const number = (word) => european ? isNumberWord(word, european) : numericWord(word);
  if (a === b || number(a) && number(b) || CALENDAR.has(a) && CALENDAR.has(b)) return false;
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
var align = (expected, actual, european) => {
  const n = expected.length;
  const m = actual.length;
  const cost = Array.from({ length: n + 1 }, (_, i2) => {
    const row = new Array(m + 1).fill(0);
    row[0] = i2;
    return row;
  });
  for (let j2 = 0; j2 <= m; j2++) cost[0][j2] = j2;
  const substitution = (i2, j2) => sameUnit(expected[i2], actual[j2], european) ? 0 : isNear(expected[i2], actual[j2], european) ? NEAR_COST : 1;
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
function collectEdits(expected, actual, pairs, european) {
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
      const matters = european ? isNumberWord(actualKeys[i], european) || EUROPEAN[european].negation.has(actualKeys[i]) : changesMeaning(actualKeys, i);
      if (repeated && !matters) continue;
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
var splitJoined = (units, other) => {
  const written = new Set(other.map((unit) => unit.key));
  const joined = /* @__PURE__ */ new Map();
  other.forEach((unit, i) => {
    const next = other[i + 1];
    if (!next || next.token === unit.token) return;
    if (/^[a-z]{2,}$/.test(unit.key) && /^[a-z]{2,}$/.test(next.key)) joined.set(unit.key + next.key, [unit.key, next.key]);
  });
  return units.flatMap((unit) => {
    const parts = written.has(unit.key) ? void 0 : joined.get(unit.key);
    return parts ? parts.map((key) => ({ key, token: unit.token })) : [unit];
  });
};
var tokenResults = (tokens, units, statuses, wrong) => {
  const perToken = tokens.map(() => []);
  units.forEach((unit, index) => perToken[unit.token].push(statuses[index]));
  return tokens.map((word, index) => {
    const list3 = perToken[index];
    const status = list3.every((s) => s === "correct") ? "correct" : list3.every((s) => s === wrong) ? wrong : "near";
    return { word, status, isCorrect: status === "correct" };
  });
};
var gradeAnswer = (input, transcript, language) => {
  const european = isEuropean(language) ? language : void 0;
  const expected = tokenize(transcript, european);
  const actual = tokenize(input, european);
  if (!european) {
    const [left, right] = [expected.units, actual.units];
    expected.units = splitJoined(left, right);
    actual.units = splitJoined(right, left);
  }
  const { expectedStatus, actualStatus, pairs } = align(
    expected.units.map((u) => u.key),
    actual.units.map((u) => u.key),
    european
  );
  const { edits, insertions } = collectEdits(expected, actual, pairs, european);
  const credit = expectedStatus.reduce((sum, s) => sum + (s === "correct" ? 1 : s === "near" ? 0.5 : 0), 0);
  return {
    edits,
    transcriptResult: tokenResults(expected.tokens, expected.units, expectedStatus, "missing"),
    originalInputResult: tokenResults(actual.tokens, actual.units, actualStatus, "extra"),
    completionPercentage: expected.units.length ? Math.max(0, credit - insertions) / expected.units.length * 100 : 100,
    units: expected.units.length
  };
};

// src/utils/eastAsian.ts
var list2 = (words) => new Set(words.split(" "));
var letter = /[\p{L}\p{N}\p{M}]/u;
var HIRAGANA = /^[\p{Script=Hiragana}ー]+$/u;
var KANA = /^[\p{Script=Hiragana}\p{Script=Katakana}ー]+$/u;
var KANJI = /[\p{Script=Han}々]/u;
function overlap(a, b) {
  const longest = Math.max(a.length, b.length);
  if (!longest) return 0;
  let row = new Array(b.length + 1).fill(0);
  for (const x of a) {
    const next = [0];
    for (let j = 1; j <= b.length; j++) next[j] = x === b[j - 1] ? row[j - 1] + 1 : Math.max(row[j], next[j - 1]);
    row = next;
  }
  return row[b.length] / longest;
}
var PARTICLES = list2("は が を に で と も の へ や か ね よ な ぞ さ から まで より だけ しか ほど ので のに けど けれど けれども とか など って ばかり くらい ぐらい でも には では とは にも へは よね かな し");
var JOINED = /^(こと|とき|もの|ところ|ため|ここ|そこ|どこ|みんな|みなさん|あと)(に|の|が|を|は|で|も|へ|と)$/u;
var ENDINGS2 = list2("ま まし ます ませ ません ました ましょう せん した して する すれ しよう た て って んで んだ った っ たら たり だら だり ったら ない なか なかっ なく なけれ ば れ れる れば られ られる せ せる させ させる たい たか たく てい てる でる てき てく ている ちゃ ちゃう ちゃっ しま しまい しまっ しまう いま いる いた います う よう しょう ろう そう すぎ すぎる ながら く くて かっ かった くだ さい ください くれ くれる なさい える えて えた いて いた");
var COPULA = /^(?:です|でした|でし|だ|だっ|だった|でしょう|だろう|なら|である)$/u;
var WordSplitter = typeof Intl === "undefined" ? void 0 : Intl.Segmenter;
var splitter;
function japaneseUnits(text) {
  if (!WordSplitter) return null;
  splitter ??= new WordSplitter("ja", { granularity: "word" });
  const parts = [...splitter.segment(text)].flatMap(({ segment, index }) => {
    const joined = JOINED.exec(segment);
    return joined ? [{ segment: joined[1], index }, { segment: joined[2], index: index + joined[1].length }] : [{ segment, index }];
  });
  const units = [];
  parts.forEach(({ segment, index }, i) => {
    const last = units.at(-1);
    const touching = last && last.to === index;
    const next = parts[i + 1]?.segment ?? "";
    const add = (kind) => units.push({ from: index, to: index + segment.length, text: segment, kind });
    const extend = (kind) => {
      last.to = index + segment.length;
      last.text += segment;
      last.kind = kind;
    };
    if (!letter.test(segment)) return add("word");
    if (touching && last.text === "で" && segment === "した") return extend("ending");
    if (touching && last.kind === "ending" && ENDINGS2.has(segment)) return extend("ending");
    if (COPULA.test(segment)) return add("ending");
    if (HIRAGANA.test(segment)) {
      const afterStem = touching && last.kind !== "particle" && letter.test(last.text);
      const stem = afterStem && (last.kind === "verb" || KANJI.test(last.text) && [...last.text].length === 1 || // 忘れ|て, 食べ|た: the stem already carries its own kana
      /[\p{Script=Han}][\p{Script=Hiragana}]+$/u.test(last.text) || HIRAGANA.test(last.text));
      const ending = segment === "か" ? /^っ/.test(next) : segment === "で" ? afterStem && /ん$/.test(last.text) : segment === "って" ? stem : segment === "し" ? afterStem && /^(?:て|た|ま|ない|なが|よう)/.test(next) : ENDINGS2.has(segment) || [...segment].length === 1 && !PARTICLES.has(segment);
      if (ending && (stem || afterStem && /^(?:し|す|さ)/.test(segment))) return extend("verb");
      if (PARTICLES.has(segment) && units.length && (segment !== "し" || afterStem)) return add("particle");
      return add(/^(?:し|い|なり|あり|でき|する|ある|いる|なる|やり|くれ|もら)/.test(segment) ? "verb" : "word");
    }
    if (touching && /^\p{Script=Han}$/u.test(last.text) && /^\p{Script=Han}+$/u.test(segment) && !/^[私僕今]$/.test(last.text)) return extend("word");
    add("word");
  });
  return units;
}
var hiragana = (text) => text.replace(/[ァ-ヶ]/g, (c) => String.fromCharCode(c.charCodeAt(0) - 96));
var loose = (text) => hiragana(text).normalize("NFD").replace(/[\u3099\u309Aーっ]/g, "").replace(/[ぁぃぅぇぉゃゅょ]/g, (c) => String.fromCharCode(c.charCodeAt(0) + 1));
function sameInKana(kanji, kana) {
  if (!KANJI.test(kanji) || !KANA.test(kana)) return false;
  const pattern = [...hiragana(kanji)].map((c) => KANJI.test(c) ? "[ぁ-ゖー]{1,4}" : c).join("");
  return new RegExp(`^${pattern}$`, "u").test(hiragana(kana));
}
function japaneseCause(unit, typed) {
  const word = unit.text;
  if (unit.kind === "particle") return "weak";
  if (unit.kind === "ending") return "ending";
  if (!typed) return "word";
  if ([...PARTICLES].some((p) => word === typed + p || typed === word + p)) return "weak";
  if (/[\p{Script=Han}]/u.test(word.at(-2) ?? "") && word.slice(0, -1) === typed.slice(0, -1) && PARTICLES.has(word.slice(-1)) && PARTICLES.has(typed.slice(-1))) return "weak";
  if (KANJI.test(word) && HIRAGANA.test(typed) && word.endsWith(typed)) return "word";
  if (hiragana(word) === hiragana(typed) || sameInKana(word, typed) || sameInKana(typed, word)) return "spelling";
  if (unit.kind === "verb") {
    const stem = /^.*[\p{Script=Han}]|^[\p{Script=Katakana}ー]+/u.exec(word)?.[0] ?? word.slice(0, 1);
    if (typed.startsWith(stem)) return "ending";
    if (word.length > stem.length && word.slice(stem.length).endsWith(typed)) return "word";
  }
  const [a, b] = [[...word], [...typed]];
  const alike = overlap(a, b) * Math.max(a.length, b.length) / Math.max(2, Math.min(a.length, b.length));
  return loose(word) === loose(typed) || alike >= 0.5 ? "sound" : "word";
}
function japaneseDifferences(grade, gaps, other) {
  const tokens = grade.transcriptResult;
  const units = japaneseUnits(tokens.map(({ word }) => word).join(""));
  if (!units) return null;
  let at = 0;
  const unitOf = tokens.map(({ word }) => {
    const index = units.findIndex(({ from, to }) => at >= from && at < to);
    at += word.length;
    return index;
  });
  const wrong = /* @__PURE__ */ new Set();
  const typed = units.map(() => []);
  const inEdit = { expected: /* @__PURE__ */ new Set(), actual: /* @__PURE__ */ new Set() };
  grade.edits.forEach(({ expected, actual }) => {
    expected.forEach((i) => inEdit.expected.add(i));
    actual.forEach((i) => inEdit.actual.add(i));
  });
  const plain = (side, used) => side.flatMap(({ word, status }, i) => !used.has(i) && status === "correct" && letter.test(word) ? [i] : []);
  const same = plain(grade.originalInputResult, inEdit.actual);
  const beside = /* @__PURE__ */ new Map();
  plain(tokens, inEdit.expected).forEach((i, n) => {
    if (same[n] === void 0) return;
    typed[unitOf[i]].push(same[n]);
    beside.set(same[n], unitOf[i]);
  });
  const inserted = [];
  for (const { expected, actual } of grade.edits) {
    if (!expected.length) {
      inserted.push(...actual);
      continue;
    }
    const unit = unitOf[expected[0]];
    if (!expected.every((i) => gaps.has(i))) expected.forEach((i) => wrong.add(unitOf[i]));
    actual.forEach((i) => {
      typed[unit].push(i);
      beside.set(i, unit);
    });
  }
  const results = [];
  for (const i of inserted) {
    let before = i - 1;
    while (before >= 0 && !beside.has(before)) before--;
    let after = i + 1;
    while (after < grade.originalInputResult.length && !beside.has(after)) after++;
    const [left, right] = [beside.get(before), beside.get(after)];
    const unit = [left, right].find((u) => u !== void 0 && wrong.has(u)) ?? (left !== void 0 && (left === right || units[left].kind === "verb" || units[left].kind === "ending") ? left : void 0);
    const text = grade.originalInputResult[i].word;
    if (unit !== void 0) {
      typed[unit].push(i);
      wrong.add(unit);
    } else if (PARTICLES.has(text)) results.push({ at: units[left ?? right ?? 0]?.to ?? 0, word: "", typed: text, cause: "weak", tokens: [] });
  }
  for (const index of wrong) {
    const unit = units[index];
    if (!unit || !letter.test(unit.text)) continue;
    const answer = typed[index].sort((a, b) => a - b).map((i) => grade.originalInputResult[i].word).join("").replace(/[^\p{L}\p{N}\p{M}ー]/gu, "");
    if (answer === unit.text) continue;
    const cause = /^[A-Za-z' -]+$/.test(unit.text) ? other(unit.text, answer) : japaneseCause(unit, answer);
    const before = units[index - 1];
    const noun = unit.kind === "particle" && before?.to === unit.from && letter.test(before.text) && !wrong.has(index - 1) ? before.text : "";
    results.push({
      at: unit.from,
      word: noun + unit.text,
      ...noun + answer && { typed: noun + answer },
      cause,
      tokens: unitOf.flatMap((u, i) => u === index ? [i] : [])
    });
  }
  return results.sort((a, b) => a.at - b.at).map(({ word, typed: answer, cause, tokens: places }) => ({ word, ...answer && { typed: answer }, cause, tokens: places }));
}
var INITIALS = [..."ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ"];
var VOWELS = [..."ㅏㅐㅑㅒㅓㅔㅕㅖㅗㅘㅙㅚㅛㅜㅝㅞㅟㅠㅡㅢㅣ"];
var FINALS = ["", ..."ㄱㄲㄳㄴㄵㄶㄷㄹㄺㄻㄼㄽㄾㄿㅀㅁㅂㅄㅅㅆㅇㅈㅊㅋㅌㅍㅎ"];
var syllables = (text) => [...text].flatMap((c) => {
  const code = c.charCodeAt(0) - 44032;
  return code < 0 || code > 11171 ? [] : [[INITIALS[Math.floor(code / 588)], VOWELS[Math.floor(code % 588 / 28)], FINALS[code % 28]]];
});
var jamo = (text) => syllables(text).flat().filter(Boolean);
var SPLIT = {
  ㄳ: ["ㄱ", "ㅅ"],
  ㄵ: ["ㄴ", "ㅈ"],
  ㄶ: ["ㄴ", "ㅎ"],
  ㄺ: ["ㄹ", "ㄱ"],
  ㄻ: ["ㄹ", "ㅁ"],
  ㄼ: ["ㄹ", "ㅂ"],
  ㄽ: ["ㄹ", "ㅅ"],
  ㄾ: ["ㄹ", "ㅌ"],
  ㄿ: ["ㄹ", "ㅍ"],
  ㅀ: ["ㄹ", "ㅎ"],
  ㅄ: ["ㅂ", "ㅅ"]
};
var ASPIRATED = { ㄱ: "ㅋ", ㄷ: "ㅌ", ㅂ: "ㅍ", ㅈ: "ㅊ", ㅅ: "ㅌ" };
var TENSE = { ㄱ: "ㄲ", ㄷ: "ㄸ", ㅂ: "ㅃ", ㅅ: "ㅆ", ㅈ: "ㅉ" };
var SAME_VOWEL = { ㅔ: "ㅐ", ㅖ: "ㅐ", ㅒ: "ㅐ", ㅚ: "ㅙ", ㅞ: "ㅙ", ㅢ: "ㅣ" };
var stop = (c) => !c ? "" : "ㄱㄲㅋ".includes(c) ? "ㄱ" : "ㄷㅅㅆㅈㅊㅌ".includes(c) ? "ㄷ" : "ㅂㅍ".includes(c) ? "ㅂ" : c;
function koreanSound(text) {
  const all = syllables(text).map((s) => [...s]);
  all.forEach((syllable, i) => {
    const next = all[i + 1];
    let [keep, move] = SPLIT[syllable[2]] ?? ["", syllable[2]];
    if (!syllable[2]) return;
    if (!next) {
      syllable[2] = stop(keep ? syllable[2] === "ㄺ" ? "ㄱ" : syllable[2] === "ㄻ" ? "ㅁ" : syllable[2] === "ㄿ" ? "ㅂ" : keep : move === "ㅎ" ? "" : move);
      return;
    }
    if (next[0] === "ㅇ" && move !== "ㅇ") {
      if (move === "ㅎ") next[0] = keep || "ㅇ";
      else next[0] = next[1] === "ㅣ" && move === "ㄷ" ? "ㅈ" : next[1] === "ㅣ" && move === "ㅌ" ? "ㅊ" : keep && move === "ㅅ" ? "ㅆ" : move;
      syllable[2] = move === "ㅎ" ? "" : stop(keep);
      return;
    }
    if (move === "ㅎ" && ASPIRATED[next[0]]) {
      next[0] = next[0] === "ㅅ" ? "ㅆ" : ASPIRATED[next[0]];
      syllable[2] = keep;
      return;
    }
    if (next[0] === "ㅎ" && ASPIRATED[stop(move)]) {
      next[0] = ASPIRATED[move === "ㅈ" ? "ㅈ" : stop(move)];
      syllable[2] = stop(keep);
      return;
    }
    if (move === "ㅎ") [keep, move] = ["", keep || "ㄷ"];
    let final = keep ? syllable[2] === "ㄺ" ? "ㄱ" : syllable[2] === "ㄻ" ? "ㅁ" : stop(keep) : stop(move);
    if ("ㄱㄷㅂ".includes(final) && final) {
      if ("ㄴㅁ".includes(next[0])) final = { ㄱ: "ㅇ", ㄷ: "ㄴ", ㅂ: "ㅁ" }[final];
      else if (TENSE[next[0]]) next[0] = TENSE[next[0]];
    }
    if (final === "ㄴ" && next[0] === "ㄹ" || final === "ㄹ" && next[0] === "ㄴ") final = next[0] = "ㄹ";
    syllable[2] = final;
  });
  return all.map(([a, b, c]) => a + (SAME_VOWEL[b] ?? b) + c).join("");
}
var KOREAN_PARTICLES = "에서는 에게서 한테서 으로는 에서도 까지는 부터는 이라도 이라는 에서 에게 한테 께서 으로 이랑 하고 부터 까지 보다 처럼 마다 밖에 조차 마저 이나 라도 에는 에도 와는 과는 만은 로는 은 는 이 가 을 를 에 의 도 만 로 와 과 랑 께 나 들".split(" ");
var AFTER_CONSONANT = list2("은 이 을 과 으로 이랑 이나 이라도 이라는");
var AFTER_VOWEL = list2("는 가 를 와 랑 나 라도");
var KOREAN_ENDING = /(?:다|요|까|죠|지|고|서|면|며|니|데|던|게|려|러|자|네|군|구나|어|아|야|해|는|은|을|기|음|듯|든|라|라고|지만|니까|도록|거든|는지|습니다|입니다|[가-힣]?[했겠였었았갔왔봤됐])$/u;
var ends = (text, particle) => {
  const stem = text.slice(0, -particle.length);
  if (!stem || !text.endsWith(particle)) return null;
  const closed = !!syllables(stem).at(-1)?.[2];
  return AFTER_CONSONANT.has(particle) && !closed || AFTER_VOWEL.has(particle) && closed ? null : stem;
};
function koreanCause(word, typed) {
  if (!typed) return "word";
  for (const particle of KOREAN_PARTICLES) {
    const stem = ends(word, particle);
    if (stem && (typed === stem || KOREAN_PARTICLES.some((other) => typed === stem + other))) return "weak";
  }
  if (koreanSound(word) === koreanSound(typed)) return "spelling";
  if (KOREAN_PARTICLES.some((other) => typed === word + other)) return "weak";
  const [a, b] = [jamo(word), jamo(typed)];
  let shared = 0;
  while (shared < a.length && a[shared] === b[shared]) shared++;
  const first = syllables(word)[0];
  const hada = /^[하해했합한할함]/.test(word) && /^[하해했합한할함]/.test(typed);
  if ((shared >= 2 || hada) && first && KOREAN_ENDING.test(word) && KOREAN_ENDING.test(typed) && [...word].length >= 2 && (hada || shared >= Math.min(a.length, b.length) / 3)) return "ending";
  return overlap(a, b) >= 0.6 ? "sound" : "word";
}
function koreanDifferences(grade, gaps, other) {
  const text = (tokens, indexes, joiner) => indexes.map((i) => tokens[i].word.normalize("NFKC").replace(/^[^\p{L}\p{N}]+|[^\p{L}\p{N}]+$/gu, "")).filter(Boolean).join(joiner);
  const edits = grade.edits.flatMap(({ expected, actual }) => expected.length > 1 && expected.length === actual.length ? expected.map((index, n) => ({ expected: [index], actual: [actual[n]] })) : [{ expected, actual }]);
  return edits.flatMap(({ expected, actual }) => {
    if (!expected.length || expected.every((i) => gaps.has(i))) return [];
    const word = text(grade.transcriptResult, expected, " ");
    const typed = text(grade.originalInputResult, actual, " ");
    if (!word || word === typed) return [];
    const bare = (value) => value.replace(/[^\p{Script=Hangul}]/gu, "");
    const cause = /^[A-Za-z' -]+$/.test(word) ? other(word, typed) : koreanCause(bare(word) || word, bare(typed));
    return [{ word, ...typed && { typed }, cause, tokens: expected }];
  });
}
function eastAsianDifferences(grade, language, gaps, other) {
  if (language === "zh") return null;
  const text = grade.transcriptResult.map(({ word }) => word).join("");
  if (/\p{Script=Hangul}/u.test(text)) return koreanDifferences(grade, gaps, other);
  if (language === "ja" ? /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}]/u.test(text) : /[\p{Script=Hiragana}\p{Script=Katakana}]/u.test(text)) {
    return japaneseDifferences(grade, gaps, other);
  }
  return null;
}

// src/utils/wordForms.ts
var FUNCTION_WORDS = new Set("a an the to of in on at for from with by as into onto about than and or but so if is am are was were be been being do does did have has had will would can could shall should may might must it its he him his her she they them their we us our you your i me my this that these those there".split(" "));
var ENDING = /(?:ies|es|s|ed|ing)$/;
var CONTRACTION = /(?:n't|'re|'ve|'ll|'m|'d|'s)$/;
var cleanWord = (word) => word.normalize("NFKC").toLowerCase().replace(/[’‘`´ʼ]/g, "'").replace(/^[^\p{L}\p{N}$€£¥%+−-]+|[^\p{L}\p{N}\p{M}%°]+$/gu, "");
var isLatinWord = (word) => /^[a-z][a-z'-]*$/.test(word);
function sameStem(a, b) {
  if (a === b || !isLatinWord(a) || !isLatinWord(b)) return false;
  const [long, short] = a.length > b.length ? [a, b] : [b, a];
  return short.length >= 2 && (long.replace(ENDING, "") === short || long.replace(/(?:d|s)$/, "") === short || long.replace(/ies$/, "y") === short || long.replace(/ing$/, "e") === short || long.replace(/([a-z])\1(?:ing|ed)$/, "$1") === short);
}

// src/utils/differenceCauses.ts
var DIFFERENCE_CAUSES = ["gap", "boundary", "weak", "ending", "sound", "word", "spelling"];
var CJK2 = /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}]/u;
var GAP_WORDS = 4;
var GAP_CHARACTERS = 6;
function inGap(grade) {
  const missing = new Set(grade.edits.filter((edit) => edit.kind === "missing").flatMap((edit) => edit.expected));
  const gaps = /* @__PURE__ */ new Set();
  let run = [];
  const close = () => {
    const limit = run.some((i) => CJK2.test(grade.transcriptResult[i].word)) ? GAP_CHARACTERS : GAP_WORDS;
    if (run.length >= limit) run.forEach((i) => gaps.add(i));
    run = [];
  };
  if (!grade.originalInputResult.some(({ word }) => cleanWord(word))) return gaps;
  grade.transcriptResult.forEach(({ word }, i) => {
    if (!cleanWord(word)) return;
    if (missing.has(i)) run.push(i);
    else close();
  });
  close();
  return gaps;
}
var SAME_SOUND = [
  "its it's",
  "your you're ur",
  "you u",
  "are r",
  "there their they're",
  "to too two",
  "whose who's",
  "hear here",
  "by buy bye",
  "for four",
  "no know",
  "new knew",
  "right write",
  "week weak",
  "our hour",
  "one won",
  "see sea",
  "be bee",
  "i eye",
  "so sew",
  "some sum",
  "son sun",
  "wear where",
  "whether weather",
  "which witch",
  "wait weight",
  "way weigh",
  "piece peace",
  "break brake",
  "meet meat",
  "read red",
  "through threw",
  "ok okay",
  "than then"
].map((group) => new Set(group.split(" ")));
var sameSound = (a, b) => SAME_SOUND.some((group) => group.has(a) && group.has(b));
var letters = (words) => fold(words.join("")).replace(/[^\p{L}\p{N}]/gu, "");
var frame = (word) => letters([word]).replace(/^kn/, "n").replace(/^wr/, "r").replace(/ph/g, "f").replace(/gh/g, "").replace(/ck/g, "k").replace(/c(?=[eiy])/g, "s").replace(/[cq]/g, "k").replace(/x/g, "ks").replace(/z/g, "s").replace(/^[aeiouy]+/, "A").replace(/[aeiouyhw]/g, "").replace(/(.)\1+/g, "$1");
function similarity(a, b) {
  const longest = Math.max(a.length, b.length);
  if (!longest) return 0;
  let previous = Array.from({ length: b.length + 1 }, (_, j) => j);
  for (let i = 1; i <= a.length; i++) {
    const current = [i];
    for (let j = 1; j <= b.length; j++) {
      current[j] = Math.min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1));
    }
    previous = current;
  }
  return 1 - previous[b.length] / longest;
}
var isSmall = (word, european) => european ? isElided(word, european) || EUROPEAN[european].functionWords.has(fold(word)) : FUNCTION_WORDS.has(word) || CONTRACTION.test(word);
function wordCause(expected, typed, european) {
  const word = expected.join(" ");
  const answer = typed.join(" ");
  if (answer) {
    if (sameSound(word, answer)) return "spelling";
    if (european ? sameEuropeanStem(fold(word), fold(answer), european) : sameStem(word, answer)) return "ending";
    if (!isSmall(word, european) && (european ? typed.length === 1 && europeanSound(word, european).length >= 2 && europeanSound(word, european) === europeanSound(answer, european) : frame(word).length >= 3 && frame(word) === frame(answer))) return "spelling";
  }
  if (expected.every((item) => isSmall(item, european))) return "weak";
  return answer && similarity(letters(expected), letters(typed)) >= 0.5 ? "sound" : "word";
}
var wordDifferences = (grade, language) => eastAsianDifferences(grade, language, inGap(grade), (word, typed) => wordCause([cleanWord(word)], typed ? [cleanWord(typed)] : []));
function diagnoseDifferences(grade, language) {
  const european = isEuropean(language) ? language : void 0;
  const gaps = inGap(grade);
  const found = new Set(gaps.size ? ["gap"] : []);
  const words = wordDifferences(grade, language);
  if (words) {
    words.forEach(({ cause }) => found.add(cause));
    return DIFFERENCE_CAUSES.filter((cause) => found.has(cause));
  }
  const text = (tokens, indexes) => indexes.map((i) => cleanWord(tokens[i].word)).filter(Boolean);
  const differences = grade.edits.filter((edit) => !edit.expected.length || !edit.expected.every((i) => gaps.has(i))).map((edit) => ({
    edit,
    expected: text(grade.transcriptResult, edit.expected),
    typed: text(grade.originalInputResult, edit.actual)
  }));
  const latin = !/[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Hangul}]/u.test(grade.transcriptResult.map(({ word }) => word).join(""));
  const follows = (a, b) => !a.length || !b.length || b[0] - a[a.length - 1] === 1;
  const groups = [];
  differences.forEach((item) => {
    const last = groups.at(-1)?.at(-1);
    if (last && follows(last.edit.expected, item.edit.expected) && follows(last.edit.actual, item.edit.actual)) groups.at(-1).push(item);
    else groups.push([item]);
  });
  for (const group of groups) {
    const expected = group.flatMap((item) => item.expected);
    const typed = group.flatMap((item) => item.typed);
    const causes = group.filter((item) => item.expected.length).map((item) => latin ? wordCause(item.expected, item.typed, european) : "word");
    const recut = latin && expected.length && typed.length && expected.length + typed.length >= 3 && !causes.includes("ending") && !causes.includes("spelling") && similarity(letters(expected), letters(typed)) >= 0.7;
    if (recut) found.add("boundary");
    else causes.forEach((cause) => found.add(cause));
  }
  return DIFFERENCE_CAUSES.filter((cause) => found.has(cause));
}

// src/utils/weakPoints.ts
var ROLE_WORDS = new Set("i me my we us our they them their you your he him his she her it its".split(" "));
var MODALS = new Set("may might must could should would can will shall".split(" "));
var FAST_WPM = 180;
var LONG = { de: 11, es: 9, fr: 9 };
var GAP_SHARE = 0.4;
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
var EUROPEAN_CUES = ["negation", "time", "direction", "degree", "relations"];
function europeanCues(tokens, language) {
  const tags = /* @__PURE__ */ new Map();
  tokens.forEach(({ word }, i) => {
    const form = fold(cleanWord(word));
    if (/[%$£€¥°]/.test(form) || form.split("-").some((part) => isNumberWord(part, language))) return tags.set(i, "numbers");
    const cue = EUROPEAN_CUES.find((key) => EUROPEAN[language][key].has(form));
    if (cue) tags.set(i, cue);
    else if (language !== "de" && i > 0 && !/[.!?…]$/.test(tokens[i - 1].word) && /^\p{Lu}\p{L}+$/u.test(word.replace(/[.,!?]+$/, "")) && !EUROPEAN[language].functionWords.has(form)) tags.set(i, "entities");
  });
  return tags;
}
function meaningCues(tokens, language) {
  if (isEuropean(language)) return europeanCues(tokens, language);
  const tags = /* @__PURE__ */ new Map();
  tokens.forEach(({ word }, i) => {
    const form = cleanWord(word);
    if (numericWord(form) || /[%$£€¥°]/.test(form) || form.split("-").some((part) => numericWord(part))) {
      tags.set(i, "numbers");
    } else if (form === "안") tags.set(i, "negation");
    else if (form === "may" && word.startsWith("May") && (i > 0 || /\d/.test(tokens[i + 1]?.word ?? ""))) tags.set(i, "time");
    else if (form.includes("n't")) tags.set(i, "negation");
    else {
      const cue = CUES.find(([, words]) => words.has(form));
      if (cue) tags.set(i, cue[0]);
      else if (i > 0 && !/[.!?…:]["'”’)]*$/.test(tokens[i - 1].word) && !FUNCTION_WORDS.has(form) && !CONTRACTION.test(form) && /^[A-Z][A-Za-z]+$/.test(word.replace(/[.,!?]$/, ""))) {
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
function europeanCategory(word, typed, kind, language) {
  const form = fold(word);
  if (isElided(word, language)) return "contractions";
  if (EUROPEAN[language].functionWords.has(form)) return "functionWords";
  if (typed && sameEuropeanStem(form, fold(typed), language)) return "wordEndings";
  if (kind === "near") return "nearMisses";
  return !form.includes(" ") && form.replace(/['-]/g, "").length >= LONG[language] ? "longWords" : null;
}
function category(word, typed, kind, language) {
  if (isEuropean(language)) return europeanCategory(word, typed, kind, language);
  if (!isLatinWord(word)) return null;
  if (CONTRACTION.test(word)) return "contractions";
  if (FUNCTION_WORDS.has(word)) return "functionWords";
  if (typed && sameStem(word, typed)) return "wordEndings";
  if (kind === "near") return "nearMisses";
  return word.replace(/['-]/g, "").length >= 8 ? "longWords" : null;
}
function fastSpeech(sentence) {
  const seconds = sentence.end - sentence.start;
  const size = (isEuropean(sentence.language) ? sentence.transcript.match(/[\p{L}\p{N}]+(?:['’-][\p{L}\p{N}]+)*/gu) : sentence.transcript.match(/[A-Za-z0-9]+(?:['’-][A-Za-z0-9]+)*/g))?.length ?? 0;
  return seconds >= 0.5 && size >= 4 && size / seconds * 60 >= FAST_WPM;
}
function inspect(sentence, grade, answered) {
  const european = isEuropean(sentence.language) ? sentence.language : void 0;
  const roles = european ? EUROPEAN[european].roles : ROLE_WORDS;
  const modals = european ? EUROPEAN[european].modals : MODALS;
  const listed = (words2, form) => words2.has(european ? fold(form) : form);
  const reference = meaningCues(grade.transcriptResult, european);
  const response = meaningCues(grade.originalInputResult, european);
  const opportunities = new Set(reference.values());
  grade.transcriptResult.forEach(({ word }) => {
    const form = cleanWord(word);
    if (european) {
      const bare = fold(form);
      if (!/^\p{Script=Latin}/u.test(bare) || isNumberWord(bare, european)) return;
      if (EUROPEAN[european].functionWords.has(bare)) opportunities.add("functionWords");
      if (roles.has(bare)) opportunities.add("relations");
      if (modals.has(bare)) opportunities.add("degree");
      if (isElided(form, european)) opportunities.add("contractions");
      if (bare.length >= 4) opportunities.add("nearMisses");
      if (bare.length >= LONG[european]) opportunities.add("longWords");
      if (isInflected(bare, european)) opportunities.add("wordEndings");
      return;
    }
    if (!isLatinWord(form)) return;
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
  const gaps = inGap(grade);
  const respelled = new Set((answered ? wordDifferences(grade, sentence.language) : null)?.flatMap(({ cause, tokens }) => cause === "spelling" ? tokens : []));
  const contrasts = /* @__PURE__ */ new Map();
  const endings = /* @__PURE__ */ new Set();
  const inserted = [];
  const phrase = (tokens, indexes) => indexes.map((index) => cleanWord(tokens[index].word)).filter(Boolean).join(" ");
  if (answered) {
    for (const edit of grade.edits) {
      const expected = phrase(grade.transcriptResult, edit.expected);
      const typed = phrase(grade.originalInputResult, edit.actual) || void 0;
      const word = expected || typed;
      if (!word) continue;
      const cues = [
        ...edit.expected.map((index) => reference.get(index)),
        // A capital the learner typed is not a name that was missed
        ...edit.actual.map((index) => response.get(index)).filter((key2) => key2 !== "entities")
      ];
      const contrast = typed && expected !== typed && listed(roles, expected) && listed(roles, typed) ? "relations" : typed && expected !== typed && listed(modals, expected) && listed(modals, typed) ? "degree" : null;
      const cue = cues.find((key2) => key2 === "negation") ?? cues.find(Boolean) ?? contrast;
      const key = cue ?? category(word, typed, edit.kind, european);
      const kind = cue && edit.kind === "near" ? "replacement" : edit.kind;
      const gap = edit.expected.length > 0 && edit.expected.every((index) => gaps.has(index));
      words.push({ word, typed, key, kind, missed: kind === "missing", impact: !!cue, ...gap && { gap } });
      if (gap || edit.expected.length > 0 && edit.expected.every((index) => respelled.has(index))) continue;
      if (key) errors.add(key);
      edit.expected.forEach((index) => {
        if (contrast) contrasts.set(index, contrast);
        if (key === "wordEndings") endings.add(index);
      });
      if (cue && !edit.expected.length) inserted.push(cue);
    }
  }
  const details = answerDetails();
  const fast = answered && quick && grade.completionPercentage < 80;
  if (fast) errors.add("fastSentences");
  for (const key of errors) opportunities.add(key);
  const score = grade.edits.length ? Math.min(99, Math.round(grade.completionPercentage)) : Math.round(grade.completionPercentage);
  return {
    diagnosis: { score, words, fast },
    skills: { keys: [...opportunities], errors: [...errors], impact: words.some((word) => word.impact) },
    details
  };
  function answerDetails() {
    const counts = {};
    const count = (key, matched) => {
      const entry = counts[key] ??= [0, 0];
      entry[1]++;
      if (matched) entry[0]++;
    };
    let total = 0;
    let gap = 0;
    let ok = 0;
    grade.transcriptResult.forEach(({ word, status }, i) => {
      const form = cleanWord(word);
      if (!form) return;
      total++;
      if (gaps.has(i)) {
        gap++;
        return;
      }
      const matched = status === "correct";
      if (matched) ok++;
      if (quick) count("fastSentences", matched);
      const cue = reference.get(i);
      if (cue && sentence.language === "ja") {
        if (i > 0 && reference.get(i - 1) === cue && !gaps.has(i - 1)) return;
        let whole = true;
        for (let j = i; reference.get(j) === cue && !gaps.has(j); j++) whole &&= grade.transcriptResult[j].status === "correct" || respelled.has(j);
        count(cue, whole);
      } else if (cue) count(cue, matched || respelled.has(i));
      const bare = european ? fold(form) : form;
      if (european ? !/^\p{Script=Latin}/u.test(bare) || isNumberWord(bare, european) : !isLatinWord(form)) return;
      const functional = (european ? EUROPEAN[european].functionWords : FUNCTION_WORDS).has(bare);
      if (functional) count("functionWords", matched);
      if (cue !== "relations" && roles.has(bare)) count("relations", contrasts.get(i) !== "relations");
      if (cue !== "degree" && modals.has(bare)) count("degree", contrasts.get(i) !== "degree");
      if (european ? isElided(form, european) : CONTRACTION.test(form)) count("contractions", matched);
      if (bare.replace(/['-]/g, "").length >= (european ? LONG[european] : 8)) count("longWords", matched);
      const inflected = european ? isInflected(bare, european) : form.length >= 4 && ENDING.test(form) && !/(?:ss|us|is)$/.test(form);
      if ((inflected || endings.has(i)) && (matched || endings.has(i))) count("wordEndings", !endings.has(i));
      if (!functional && bare.length >= 4 && !endings.has(i) && (matched || status === "near")) count("nearMisses", matched);
    });
    inserted.forEach((key) => count(key, false));
    return {
      words: total,
      gap,
      ok,
      done: gap < total * GAP_SHARE,
      skills: counts,
      causes: answered ? diagnoseDifferences(grade, sentence.language) : []
    };
  }
}
var measureAnswer = (sentence, grade) => {
  const { skills, details } = inspect(sentence, grade, !!sentence.userInput?.trim());
  return { ...skills, details };
};

// src/utils/coach.ts
function measurementId() {
  if (typeof crypto.randomUUID === "function") return crypto.randomUUID();
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
}
function wordContrasts(grade, language) {
  const whole = wordDifferences(grade, language);
  if (whole) {
    const seen = /* @__PURE__ */ new Set();
    return whole.filter(({ word, typed = "" }) => word && word.length <= 56 && typed.length <= 56 && !/[@:/]/.test(word + typed) && !seen.has(word) && seen.add(word)).slice(0, 10).map(({ word, typed }) => typed ? { word, typed } : { word });
  }
  const phrase = (tokens, indexes) => {
    if (!indexes.length || indexes.length > 4) return "";
    const parts = indexes.map((i) => tokens[i].word.normalize("NFKC").replace(/[’‘]/g, "'").replace(/^[^\p{L}\p{N}]+|[^\p{L}\p{N}]+$/gu, "").toLowerCase()).filter(Boolean);
    const text = parts.join(parts.some((p) => /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}]/u.test(p)) ? "" : " ");
    return text.length <= 56 && !/[@:/]/.test(text) ? text : "";
  };
  const words = /* @__PURE__ */ new Map();
  const gaps = inGap(grade);
  for (const edit of grade.edits) {
    if (edit.expected.length && edit.expected.every((i) => gaps.has(i))) continue;
    const word = phrase(grade.transcriptResult, edit.expected);
    const typed = phrase(grade.originalInputResult, edit.actual);
    if (!word || words.has(word) || word === typed) continue;
    words.set(word, typed ? { word, typed } : { word });
    if (words.size === 10) break;
  }
  return [...words.values()];
}
var coachEvent = (index, sentence, review, listening = {}) => {
  const grade = gradeAnswer(sentence.userInput ?? "", sentence.transcript, sentence.language);
  const { details, ...skills } = measureAnswer(sentence, grade);
  return {
    id: measurementId(),
    index,
    score: Math.min(grade.edits.length ? 99 : 100, Math.round(grade.completionPercentage)),
    units: Math.max(1, grade.units),
    review: review || !!listening.second,
    wrongWords: wordContrasts(grade, sentence.language),
    ...skills,
    details: { ...details, ...listening }
  };
};

// <stdin>
var entries = JSON.parse((0, import_node_fs.readFileSync)(0, "utf8"));
var graded = entries.map(({ index, transcript, userInput, start, end, language }) => {
  const { score, units, keys, errors, impact, wrongWords, details } = coachEvent(index, { transcript, userInput, start, end, language }, false);
  return { score, units, skills: keys, errors, impact, wrong_words: wrongWords, details };
});
process.stdout.write(JSON.stringify(graded));
