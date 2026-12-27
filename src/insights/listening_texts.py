"""The listening report's fixed sentences in Spanish, French and German, in that order; the other languages are in
listening_analysis.py, which joins the two. Every key and placeholder there must be here (tests/test_new_languages.py)."""

LABELS = {
    'functionWords': (
        'palabras funcionales',
        'mots-outils',
        'Funktionswörter',
    ),
    'wordEndings': (
        'terminaciones',
        'terminaisons',
        'Wortendungen',
    ),
    'contractions': (
        'contracciones',
        'contractions',
        'Kurzformen',
    ),
    'numbers': (
        'números y cantidades',
        'nombres et quantités',
        'Zahlen und Mengen',
    ),
    'nearMisses': (
        'grafías parecidas',
        'orthographes proches',
        'ähnliche Schreibweisen',
    ),
    'longWords': (
        'palabras largas',
        'mots longs',
        'lange Wörter',
    ),
    'fastSentences': (
        'frases rápidas',
        'phrases rapides',
        'schnellere Sätze',
    ),
    'direction': (
        'dirección del cambio',
        'sens de l’évolution',
        'Richtung der Veränderung',
    ),
    'relations': (
        'relaciones',
        'relations',
        'Beziehungen',
    ),
    'degree': (
        'grado y alcance',
        'degré et portée',
        'Grad und Umfang',
    ),
    'time': (
        'expresiones de tiempo',
        'expressions de temps',
        'Zeitangaben',
    ),
    'negation': (
        'negación',
        'négation',
        'Verneinung',
    ),
    'entities': (
        'nombres',
        'noms propres',
        'Namen',
    ),
    'main_idea': (
        'idea principal',
        'idée principale',
        'Kernaussage',
    ),
    'details': (
        'detalles de apoyo',
        'détails secondaires',
        'Nebendetails',
    ),
    'accuracy': (
        'coherencia con la fuente',
        'fidélité à la source',
        'Übereinstimmung mit der Quelle',
    ),
    'contrast': (
        'contrastes',
        'contrastes',
        'Gegensätze',
    ),
    'cause': (
        'causas y consecuencias',
        'causes et conséquences',
        'Ursachen und Folgen',
    ),
    'condition': (
        'condiciones',
        'conditions',
        'Bedingungen',
    ),
    'roles': (
        'quién hizo qué a quién',
        'qui a fait quoi à qui',
        'wer was mit wem tut',
    ),
}
COPY = {
    'baseline': (
        'Tus primeros intentos abarcan {sentences} frases de {videos} videos.',
        'Vos premiers essais portent sur {sentences} phrases de {videos} vidéos.',
        'Deine ersten Versuche umfassen {sentences} Sätze aus {videos} Videos.',
    ),
    'priority': (
        'Empieza por «{skill}». Hubo diferencias en {errors} de {total} frases relevantes, en {videos} videos.',
        'Commencez par « {skill} ». Des différences apparaissent dans {errors} phrases concernées sur {total}, dans {videos} vidéos.',
        'Beginne mit „{skill}“. Abweichungen gab es in {errors} von {total} passenden Sätzen aus {videos} Videos.',
    ),
    'limited': (
        'Aún no hay un objetivo claro que se repita entre videos. Prueba un fragmento nuevo antes de sacar conclusiones.',
        'Aucun objectif récurrent net ne se dégage encore d’une vidéo à l’autre. Testez un nouvel extrait avant de conclure.',
        'Über mehrere Videos hinweg zeigt sich noch kein klarer Schwerpunkt. Prüfe einen neuen Ausschnitt, bevor du Schlüsse ziehst.',
    ),
    'strength': (
        'En «{skill}», sin diferencias marcadas en {matched} de {total} frases.',
        '« {skill} » : aucune différence signalée dans {matched} phrases sur {total}.',
        '„{skill}“: keine Abweichung in {matched} von {total} Sätzen.',
    ),
    'recovered': (
        'En tu última práctica coincidiste exactamente con los subtítulos en {fixed} de {attempted} frases que antes tenían diferencias.',
        'Lors de votre dernier entraînement, {fixed} des {attempted} phrases qui présentaient des différences étaient identiques aux sous-titres.',
        'Bei deiner letzten Übung stimmten {fixed} von {attempted} Sätzen, die vorher abwichen, genau mit den Untertiteln überein.',
    ),
    'tip': (
        'Céntrate en «{skill}». Oculta el texto, repite un ejemplo, escribe la expresión relevante y compárala con los subtítulos.',
        'Travaillez «\xa0{skill}\xa0». Masquez le texte, réécoutez un exemple, écrivez le passage concerné, puis comparez-le aux sous-titres.',
        'Schwerpunkt: „{skill}“. Verdecke den Text, spiel ein Beispiel ab, schreib die betreffende Wendung auf und vergleiche sie dann mit den Untertiteln.',
    ),
    'transfer': (
        'Elige un video nuevo de nivel parecido. Cuenta la idea principal antes de comprobar las palabras exactas.',
        'Choisissez une nouvelle vidéo de niveau similaire. Reformulez l’idée principale avant de vérifier les mots exacts.',
        'Wähle ein neues Video auf ähnlichem Niveau. Gib die Kernaussage wieder, bevor du den genauen Wortlaut prüfst.',
    ),
    'long': (
        'En los últimos {span} videos hasta este hito, las puntuaciones de primer intento de nivel {level} fueron {previous}% (frases: {previousSentences}) en la primera mitad y {current}% (frases: {sentences}) en la segunda.',
        'Sur les {span} dernières vidéos à ce palier, les notes au premier essai (niveau {level}) étaient de {previous}\xa0% (phrases\xa0: {previousSentences}) dans la première moitié et de {current}\xa0% (phrases\xa0: {sentences}) dans la seconde.',
        'Unter den letzten {span} Videos lagen die ersten Versuche auf Stufe {level} in der ersten Hälfte bei {previous} % ({previousSentences} Sätze), in der zweiten bei {current} % ({sentences} Sätze).',
    ),
    'unmatched': (
        'Los últimos {span} videos no ofrecen suficientes primeros intentos comparables de una misma dificultad.',
        'Les {span} dernières vidéos n’offrent pas assez de premiers essais comparables à une difficulté commune.',
        'Die letzten {span} Videos liefern nicht genug vergleichbare erste Versuche auf gleicher Schwierigkeitsstufe.',
    ),
    'saved': (
        'Las respuestas guardadas reflejan un momento concreto y pueden incluir cambios. Solo los primeros intentos verificados entran en las comparaciones.',
        'Les réponses enregistrées reflètent un moment donné et peuvent avoir été modifiées. Seuls les premiers essais vérifiés entrent dans les comparaisons.',
        'Gespeicherte Antworten sind Momentaufnahmen und können Bearbeitungen enthalten. Nur geprüfte Erstversuche fließen in Vergleiche ein.',
    ),
    'words': (
        'La muestra palabra por palabra contiene {sentences} frases.',
        'L’échantillon mot à mot contient {sentences} phrases.',
        'Die Stichprobe Wort für Wort enthält {sentences} Sätze.',
    ),
    'semantic': (
        'Contaste {semanticCount} frases con tus palabras. La precisión comprueba contradicciones, no omisiones.',
        'Vous avez reformulé {semanticCount} phrases. Le critère d’exactitude repère les contradictions, pas les omissions.',
        'Du hast {semanticCount} Sätze nacherzählt. Die Genauigkeit prüft Widersprüche, nicht Auslassungen.',
    ),
    'combined': (
        'En {sampleCount} frases distintas, la coincidencia de palabras y la versión propia se puntúan por separado.',
        'Sur {sampleCount} phrases distinctes, la correspondance des mots et la reformulation sont notées séparément.',
        'Bei {sampleCount} verschiedenen Sätzen werden Wortübereinstimmung und Nacherzählung getrennt bewertet.',
    ),
    'pairs': (
        'Solo los {count} pares de la misma frase completados antes de ver el texto permiten una comparación directa.',
        'Seules les {count} paires sur la même phrase, terminées avant l’affichage du texte, permettent une comparaison directe.',
        'Nur die {count} Paare zum selben Satz, die vor dem Aufdecken fertig waren, erlauben einen direkten Vergleich.',
    ),
    'unpaired': (
        'Hay muy pocas respuestas emparejadas para comparar directamente las palabras y el significado.',
        'Il y a trop peu de réponses appariées pour comparer directement les mots et le sens.',
        'Es gibt zu wenige gepaarte Antworten, um Wortlaut und Bedeutung direkt zu vergleichen.',
    ),
    'small': (
        'La muestra es demasiado pequeña para detectar un patrón estable. Prueba más fragmentos de videos distintos.',
        'L’échantillon est trop petit pour dégager une tendance stable. Essayez d’autres extraits de vidéos différentes.',
        'Die Stichprobe ist zu klein für ein stabiles Muster. Übe weitere Ausschnitte aus verschiedenen Videos.',
    ),
    'meaningTip': (
        'Cuenta la idea principal sin subtítulos. Luego repite el audio y contrasta «{skill}» con el original.',
        'Reformulez l’idée principale sans les sous-titres. Puis réécoutez l’audio et vérifiez «\xa0{skill}\xa0» par rapport à l’original.',
        'Gib die Kernaussage ohne Untertitel wieder. Spiel dann den Ton erneut ab und prüfe „{skill}“ am Original.',
    ),
    'meaningStrength': (
        'En «{skill}», nota máxima en {matched} de {total} versiones propias.',
        '« {skill} » : note maximale pour {matched} reformulations sur {total}.',
        'Volle Punktzahl für „{skill}“ in {matched} von {total} Nacherzählungen.',
    ),
    'meaningLong': (
        'En los últimos {span} videos, las primeras versiones de nivel {level} promediaron {previous}% (frases: {previousSentences}) en la primera mitad y {current}% (frases: {sentences}) en la segunda.',
        'Sur les {span} dernières vidéos, les premières reformulations (niveau {level}) atteignaient en moyenne {previous}\xa0% (phrases\xa0: {previousSentences}) dans la première moitié et {current}\xa0% (phrases\xa0: {sentences}) dans la seconde.',
        'Bei den letzten {span} Videos erreichten die ersten Nacherzählungen auf Stufe {level} in der ersten Hälfte im Schnitt {previous} % ({previousSentences} Sätze), in der zweiten {current} % ({sentences} Sätze).',
    ),
}

# Added with the types of difference, in every language: en, zh, zhTraditional, ja, ko, es, fr, de.
CAUSES = {
    'gap': ('a whole stretch left out', '整段没写出', '整段沒寫出', 'まとまった抜け', '긴 구간 누락',
            'un tramo entero sin escribir', 'un passage entier manquant', 'eine ganze Passage fehlt'),
    'boundary': ('words split in the wrong place', '切词位置不同', '斷詞位置不同', '語の区切り違い', '단어 경계 차이',
                 'palabras cortadas en otro lugar', 'des mots mal découpés', 'falsch getrennte Wörter'),
    'weak': ('small, weakly said words', '弱读的小词', '弱讀的小詞', '弱く発音される語', '약하게 발음되는 단어',
             'palabras átonas', 'des petits mots peu accentués', 'schwach betonte kleine Wörter'),
    'ending': ('word endings', '词尾', '詞尾', '語尾', '어미',
               'terminaciones', 'des terminaisons', 'Wortendungen'),
    'sound': ('words that look or sound alike', '相近的词', '相近的詞', '似た語', '비슷한 단어',
              'palabras parecidas', 'des mots proches', 'ähnliche Wörter'),
    'word': ('main words missing or replaced', '实词缺失或写成别的词', '實詞缺失或寫成別的詞', '内容語の抜けや置き換え',
             '핵심 단어 누락 또는 바뀜', 'palabras principales ausentes o cambiadas', 'des mots pleins absents ou remplacés',
             'fehlende oder ersetzte Inhaltswörter'),
    'spelling': ('spelling only', '仅拼写不同', '僅拼寫不同', 'つづりだけの違い', '철자만 다름',
                 'solo la ortografía', 'l’orthographe seulement', 'nur die Schreibweise'),
}
ADDED = {
    'unfinished': (
        '{incomplete} more have a large part left out. They are listed separately and do not lower any skill.',
        '另有 {incomplete} 句缺了大段内容，单独列出，不拉低各项能力。',
        '另有 {incomplete} 句缺了大段內容，單獨列出，不拉低各項能力。',
        'このほか {incomplete} 文は大部分が空いています。別に集計し、各スキルの評価には含めません。',
        '이 밖에 {incomplete}문장은 많은 부분이 비어 있어 따로 집계했고 항목별 점수에는 넣지 않았습니다.',
        'Otras {incomplete} tienen una gran parte sin escribir. Se muestran aparte y no bajan ninguna habilidad.',
        '{incomplete} autres ont une grande partie manquante. Elles sont comptées à part et ne font baisser aucune compétence.',
        'Bei {incomplete} weiteren fehlt ein großer Teil. Sie zählen gesondert und senken keine Fertigkeit.'),
    'finished': (
        'You wrote out {complete} of {sentences} sentences.', '{sentences} 句中，你完整作答了 {complete} 句。',
        '{sentences} 句中，你完整作答了 {complete} 句。', '{sentences} 文のうち {complete} 文を書き取りました。',
        '{sentences}문장 중 {complete}문장을 끝까지 받아썼습니다.', 'Escribiste completas {complete} de {sentences} frases.',
        'Vous avez écrit en entier {complete} phrases sur {sentences}.',
        'Du hast {complete} von {sentences} Sätzen vollständig geschrieben.'),
    'collecting': (
        'Weak areas are named once {needed} complete answers from at least three videos are in.',
        '完整作答满 {needed} 句、来自至少 3 个视频后，才会判断弱项。',
        '完整作答滿 {needed} 句、來自至少 3 部影片後，才會判斷弱項。',
        '弱点の判定は、3 本以上の動画で {needed} 文を書き取ってから行います。',
        '동영상 3개 이상에서 {needed}문장을 끝까지 받아쓰면 약점을 판단합니다.',
        'Los puntos débiles se indican a partir de {needed} respuestas completas de al menos tres videos.',
        'Les points faibles sont indiqués à partir de {needed} réponses complètes, sur au moins trois vidéos.',
        'Schwächen werden ab {needed} vollständigen Antworten aus mindestens drei Videos benannt.'),
    'early': (
        'This is an early look and may change with more practice.', '目前是初步观察，继续练习后可能变化。',
        '目前是初步觀察，繼續練習後可能變化。', '現時点では初期の観察で、練習が進むと変わる可能性があります。',
        '아직 초기 관찰이며 연습이 쌓이면 달라질 수 있습니다.', 'Es una primera impresión y puede cambiar con más práctica.',
        'C’est un premier aperçu, qui peut évoluer avec la pratique.',
        'Das ist ein erster Eindruck und kann sich mit mehr Übung ändern.'),
    'priorityWords': (
        'Start with {skill}: {errors} of {total} such words differed, clearly more than your other words.',
        '建议先练{skill}：相关 {total} 个词中有 {errors} 个出现差异，明显多于其他词。',
        '建議先練{skill}：相關 {total} 個詞中有 {errors} 個出現差異，明顯多於其他詞。',
        'まず「{skill}」を練習しましょう。該当する {total} 語のうち {errors} 語が異なり、ほかの語より明らかに多めです。',
        '먼저 {skill} 항목을 연습하세요. 관련 단어 {total}개 중 {errors}개가 달라 다른 단어보다 뚜렷하게 많았습니다.',
        'Empieza por «{skill}»: {errors} de {total} palabras de este tipo no coincidieron, claramente más que el resto.',
        'Commencez par « {skill} » : {errors} mots de ce type sur {total} diffèrent, nettement plus que les autres.',
        'Beginne mit „{skill}“: {errors} von {total} solchen Wörtern wichen ab, deutlich mehr als bei anderen Wörtern.'),
    'even': (
        'No single skill stands out as weaker than the rest.', '目前没有哪一项明显弱于其他项。',
        '目前沒有哪一項明顯弱於其他項。', 'ほかより明らかに弱い項目は見られません。', '다른 항목보다 뚜렷하게 약한 항목은 없습니다.',
        'Ninguna habilidad destaca como más débil que las demás.', 'Aucune compétence ne ressort comme plus faible que les autres.',
        'Keine Fertigkeit ist deutlich schwächer als die übrigen.'),
    'pattern': (
        'The most common difference: {cause}, in {count} sentences.', '最常见的差异是“{cause}”，出现在 {count} 句中。',
        '最常見的差異是「{cause}」，出現在 {count} 句中。', '最も多い違いは「{cause}」で、{count} 文にあります。',
        '가장 흔한 차이는 ‘{cause}’이며 {count}문장에서 나타났습니다.', 'La diferencia más frecuente: {cause}, en {count} frases.',
        'La différence la plus fréquente : {cause}, dans {count} phrases.',
        'Die häufigste Abweichung: {cause}, in {count} Sätzen.'),
    'strengthWords': (
        'You matched {matched} of {total} words for {skill}.', '{skill}相关的 {total} 个词中，{matched} 个与原文一致。',
        '{skill}相關的 {total} 個詞中，{matched} 個與原文一致。', '「{skill}」では該当する {total} 語中 {matched} 語が一致しました。',
        '{skill} 관련 단어 {total}개 중 {matched}개가 원문과 일치했습니다.', 'En «{skill}», acertaste {matched} de {total} palabras.',
        '« {skill} » : {matched} mots justes sur {total}.', '„{skill}“: {matched} von {total} Wörtern stimmten.'),
    'tip_gap': (
        'For long sentences, write the words you are sure of first. Replay and fill in one part at a time.',
        '遇到长句，先写下有把握的词，再重听，每次补一段。', '遇到長句，先寫下有把握的詞，再重聽，每次補一段。',
        '長い文は、まず確かな語だけ書き、聴き直しながら一か所ずつ埋めましょう。',
        '긴 문장은 확실한 단어부터 쓰고 다시 들으며 한 부분씩 채우세요.',
        'En frases largas, escribe primero lo que tienes claro. Repite y completa una parte cada vez.',
        'Pour les phrases longues, écrivez d’abord les mots sûrs, puis réécoutez en complétant une partie à la fois.',
        'Schreib bei langen Sätzen zuerst die sicheren Wörter. Höre erneut und ergänze jeweils einen Teil.'),
    'tip_boundary': (
        'Replay slowly and read your version aloud. Check where one word ends and the next begins.',
        '放慢重听，并读出自己写的内容，核对前后两个词在哪里分开。', '放慢重聽，並讀出自己寫的內容，核對前後兩個詞在哪裡分開。',
        'ゆっくり聴き直し、自分の文を声に出して、語の切れ目を確かめましょう。',
        '천천히 다시 들으며 쓴 문장을 소리 내어 읽고 단어가 나뉘는 곳을 확인하세요.',
        'Repite despacio y lee tu versión en voz alta. Comprueba dónde acaba una palabra y empieza la siguiente.',
        'Réécoutez lentement et lisez votre version à voix haute. Vérifiez où finit un mot et où commence le suivant.',
        'Höre langsam nach und lies deine Fassung laut. Prüfe, wo ein Wort endet und das nächste beginnt.'),
    'tip_weak': (
        'After writing the main words, replay only for the small words between them, then check the grammar.',
        '写完实词后再听一遍，只留意中间的小词，再用语法检查。', '寫完實詞後再聽一遍，只留意中間的小詞，再用語法檢查。',
        '内容語を書いたら、その間の小さな語だけに注意してもう一度聴き、文法で確かめましょう。',
        '핵심 단어를 쓴 뒤 그 사이의 작은 단어만 들으며 문법으로 확인하세요.',
        'Tras escribir las palabras principales, repite atendiendo solo a las pequeñas y revisa la gramática.',
        'Après les mots principaux, réécoutez en ne visant que les petits mots, puis vérifiez la grammaire.',
        'Höre nach den Hauptwörtern noch einmal nur auf die kleinen Wörter und prüfe dann die Grammatik.'),
    'tip_ending': (
        'Replay for the last sound of each verb and noun. Then check tense and number.',
        '重听动词和名词的结尾，再核对时态和单复数。', '重聽動詞和名詞的結尾，再核對時態和單複數。',
        '動詞と名詞の最後の音に注意して聴き、時制と数を確かめましょう。',
        '동사와 명사의 끝소리를 다시 듣고 시제와 단수·복수를 확인하세요.',
        'Repite atendiendo al final de verbos y nombres. Luego revisa tiempo y número.',
        'Réécoutez la fin des verbes et des noms, puis vérifiez le temps et le nombre.',
        'Achte beim Wiederholen auf das Ende von Verben und Nomen. Prüfe dann Zeitform und Zahl.'),
    'tip_sound': (
        'Say both words, yours and the original. Replay until you can tell them apart, then write the sentence again.',
        '把你写的词和原词都读一遍，重听到能分清，再写整句。', '把你寫的詞和原詞都讀一遍，重聽到能分清，再寫整句。',
        '自分の語と原文の語を声に出し、区別できるまで聴いてから、文全体を書き直しましょう。',
        '내가 쓴 단어와 원래 단어를 모두 읽고 구별될 때까지 들은 뒤 문장을 다시 쓰세요.',
        'Pronuncia tu palabra y la original. Repite hasta distinguirlas y vuelve a escribir la frase.',
        'Dites votre mot et l’original. Réécoutez jusqu’à les distinguer, puis réécrivez la phrase.',
        'Sprich dein Wort und das Original. Höre, bis du sie unterscheidest, und schreib den Satz neu.'),
    'tip_word': (
        'Learn the word with its sound first. Then find it in the sentence and write the words around it.',
        '先把这个词的读音和意思记熟，再回到句中找出它，写下前后的词。', '先把這個詞的讀音和意思記熟，再回到句中找出它，寫下前後的詞。',
        'まず語の音と意味を覚え、文の中で聴き取り、前後の語と一緒に書きましょう。',
        '먼저 단어의 소리와 뜻을 익힌 뒤 문장에서 찾아 앞뒤 단어와 함께 쓰세요.',
        'Aprende primero la palabra con su sonido. Luego localízala en la frase y escribe lo que la rodea.',
        'Apprenez d’abord le mot avec sa prononciation. Repérez-le ensuite dans la phrase et écrivez ce qui l’entoure.',
        'Lerne zuerst das Wort mit seinem Klang. Finde es dann im Satz und schreib die Wörter darum herum.'),
}
