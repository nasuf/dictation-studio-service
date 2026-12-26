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
