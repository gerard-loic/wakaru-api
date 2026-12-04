
from custom.libs.modelhelper import ModelHelper, resolve_model
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session
import random
import json
import logging
from custom.libs.trainingconf import TRAININGCONF

#Nombre minimum d'éléments pour proposer un sujet ou un focus
MIN_ITEMS = 5

#Sujets tirés au hasard par le mode mix
MIX_SUBJECTS = ["words", "hiraganas", "katakanas", "kanjis", "sentences"]

#Sujets qui mélangent les MIX_SUBJECTS ; "favorites" ne tire que parmi les favoris de l'utilisateur
MIXED_SUBJECTS = ["mix", "favorites"]

#Nombre minimum de favoris (tous types confondus) pour proposer le sujet favorites
MIN_FAVORITES = 5

#Sujets sans mode "français" : dans les favoris, le son (reading) y remplace le français
KANA_SUBJECTS = ["hiraganas", "katakanas"]

#Nombre maximum de leurres écartés (car synonymes ou homonymes de la réponse) par question
MAX_REJECTED_PROPOSITIONS = 20

#Programme d'un thème : nombre de jours, sujets d'entraînement et type "exercice du thème"
PROGRAM_DAYS = 7
PROGRAM_SUBJECTS = ["words", "katakanas", "hiraganas", "sentences", "kanjis"]
PROGRAM_EXERCISES_TYPE = "exercises"
#Types dont au moins un exercice doit figurer chaque jour du programme
PROGRAM_CORE_TYPES = ["words", "sentences", PROGRAM_EXERCISES_TYPE]


class _TrainingSettings(BaseSettings):
    """Paramètres des entraînements, lus dans le `.env` du projet (préfixe `WAKARU_`)."""

    # Nombre d'exercices proposés chaque jour dans le programme d'un thème.
    program_exercises_per_day: int = 3

    model_config = SettingsConfigDict(env_file=".env", env_prefix="WAKARU_", extra="ignore")


_training_settings = _TrainingSettings()


class TrainingHelper:

    def getConfiguration(db: Session, user_id:int)->dict:
        model = ModelHelper(db)
        out = {"subjects" : []}
        for subject in TRAININGCONF:
            api = TRAININGCONF[subject]["api"]

            #Le sujet kanjis n'est proposé qu'à partir de MIN_ITEMS kanjis connus
            if subject == "kanjis" and TrainingHelper._countKnown(model, user_id, subject, "random") < MIN_ITEMS:
                continue

            #Le sujet favorites n'est proposé qu'à partir de MIN_FAVORITES favoris
            if subject == "favorites" and sum(
                TrainingHelper._countKnown(model, user_id, s, "favorites") for s in MIX_SUBJECTS
            ) < MIN_FAVORITES:
                continue

            #Les focus weakness et revision ne sont proposés qu'à partir de MIN_ITEMS éléments
            #concernés, le focus progressive tant qu'il reste des éléments non maîtrisés
            focus = [
                f for f in api["focus"]
                if (f["focus"] not in ("weakness", "revision") or TrainingHelper._countKnown(model, user_id, subject, f["focus"]) >= MIN_ITEMS)
                and (f["focus"] != "progressive" or TrainingHelper._countKnown(model, user_id, subject, "progressive") > 0)
            ]
            out["subjects"].append({**api, "focus" : focus})

        return out

    def _countKnown(model:ModelHelper, user_id:int, subject:str, focus:str)->int:
        conf = TRAININGCONF[subject]
        return model.countKnown(table=subject, user_id=user_id, focus=focus, filters=conf["item_filters"])

    def getThemeProgram(db: Session, user_id:int, theme_id:int, per_day:int|None = None)->dict:
        """
        Génère le programme de `user_id` sur le thème `theme_id` : un dict
        {"day1" : [...], ..., "day7" : [...]}, chaque jour listant `per_day` exercices
        (par défaut WAKARU_PROGRAM_EXERCISES_PER_DAY) tous différents.

        Règles :
        - chaque exercice du thème est placé exactement une fois dans la semaine,
          sur des jours différents tant que c'est possible ;
        - chaque jour compte au moins un exercice "cœur" (vocabulaire, phrases ou
          exercice du thème), si des candidats existent ;
        - le reste est complété au hasard (type tiré au hasard, puis un exercice de ce type).

        Un jour compte moins de `per_day` exercices s'il n'y a pas assez de combinaisons
        disponibles.

        Rien n'est écrit en base. Les `user_knowledge` du thème doivent déjà exister :
        ils déterminent ce qui est possible pour l'utilisateur.
        """
        if per_day is None:
            per_day = _training_settings.program_exercises_per_day

        candidates = TrainingHelper._getProgramCandidates(db, user_id, theme_id)

        #Exercices du thème : répartis une seule fois chacun, hors du tirage quotidien
        theme_exercises = candidates.pop(PROGRAM_EXERCISES_TYPE, [])
        days = {day : [] for day in range(1, PROGRAM_DAYS + 1)}
        random.shuffle(theme_exercises)
        for exercise in theme_exercises:
            #Jours distincts en priorité, puis les jours les moins chargés
            free = [d for d, items in days.items() if len(items) == min(len(x) for x in days.values())]
            days[random.choice(free)].append({**exercise, "done" : False})

        out = {}
        for day, items in days.items():
            #Tirage sans remise : deux exercices identiques sont impossibles le même jour
            remaining = {type_ : list(c) for type_, c in candidates.items()}

            def draw(types:list)->None:
                type_ = random.choice(types)
                pool = remaining[type_]
                items.append({**pool.pop(random.randrange(len(pool))), "done" : False})
                if not pool:
                    del remaining[type_]

            #Au moins un exercice cœur par jour
            has_core = any(i["type"] in PROGRAM_CORE_TYPES for i in items)
            core = [t for t in PROGRAM_CORE_TYPES if t in remaining]
            if not has_core and core and len(items) < per_day:
                draw(core)

            while remaining and len(items) < per_day:
                draw(list(remaining))

            random.shuffle(items)
            out[f"day{day}"] = items

        return out

    def initThemeProgram(db: Session, theme_id:int, user_id:int|None = None)->None:
        """
        Stocke le programme du thème dans `details` des `user_knowledge` de `theme_id`
        (uniquement celui de `user_id` s'il est fourni). À appeler une fois tous les
        `user_knowledge` du thème créés. Les lignes ayant déjà un programme ne sont pas
        modifiées. Ne commit pas : au caller de valider la transaction.
        """
        uk = resolve_model("user_knowledge").python_class
        query = select(uk).where(
            uk.entity_name == resolve_model("theme").name,
            uk.entity_id == theme_id,
            uk.details.is_(None),
            uk.deleted_at.is_(None)
        )
        if user_id is not None:
            query = query.where(uk.user_id == user_id)

        for knowledge in db.execute(query).scalars().all():
            program = TrainingHelper.getThemeProgram(db, knowledge.user_id, theme_id)
            knowledge.details = json.dumps(program, ensure_ascii=False)
        db.flush()

    def _getProgramCandidates(db: Session, user_id:int, theme_id:int)->dict:
        """
        Retourne les exercices réalisables par `user_id` sur ce thème, groupés par type.
        Les types sans exercice réalisable sont absents.
        """
        model = ModelHelper(db)
        out = {}

        for api in TrainingHelper.getConfiguration(db, user_id)["subjects"]:
            subject = api["subject"]
            if subject not in PROGRAM_SUBJECTS:
                continue

            #Un focus sans élément ferait échouer l'entraînement (ex. thème sans phrase)
            focus = [f for f in api["focus"] if TrainingHelper._countKnown(model, user_id, subject, f["focus"]) > 0]

            items = [
                {
                    "type" : subject,
                    "element_from" : m["element_from"],
                    "element_to" : m["element_to"],
                    "focus" : f["focus"],
                    "name" : TRAININGCONF[subject]["program_names"][f["focus"]]
                }
                #Les modes expérimentaux ne sont jamais programmés
                for m in api["modes"] if not m.get("experimental", False) for f in focus
            ]
            if items:
                out[subject] = items

        exercises = model.getKnown(table="exercises", user_id=user_id, filters={"theme_id" : theme_id})
        if exercises:
            out[PROGRAM_EXERCISES_TYPE] = [
                {"type" : PROGRAM_EXERCISES_TYPE, "name" : e.name, "exercise_id" : e.id}
                for e in exercises
            ]

        return out

    def __init__(self, db: Session, user_id:int, subject:str, element_from:str, element_to:list, focus:str, number:int|None=None):
        """
        Subjects : words, hiraganas, katakanas, kanjis, sentences, mix, favorites (mix limité aux favoris)
        element_from : char, reading, french, char_or_reading (mix)
        element_to : char, reading, french, char_or_reading (mix), drawing (hiraganas et katakanas)
        focus : theme, weakness, random, revision, progressive (hiraganas et katakanas)
        number : nombre de questions ; par défaut la clé `nb_items` du sujet dans TRAININGCONF
                
        """
        
        self._db = db
        self._user_id = user_id
        self._model = ModelHelper(db)
        self._logger = logging.getLogger("sylo_api.traininghelper")

        #Vérification des conformités
        if subject not in ["words","hiraganas","katakanas","kanjis","sentences","mix","favorites"]:
            raise Exception(f"Subject {subject} not supported")
        
        if element_from not in ["char", "reading", "french", "char_or_reading"]:
            raise Exception(f"Element_from {element_from} not supported")
        
        for et in element_to:
            if et not in ["char", "reading", "french", "char_or_reading", "drawing"]:
                raise Exception(f"Element_to {et} not supported")

        conf = TrainingHelper.getConfiguration(db, user_id)
        subject_found = False
        focus_found = False
        element_from_found = False
        element_to_found = False
        for c in conf["subjects"]:
            if c["subject"]==subject:
                self._logger.error("subject OK")
                subject_found = True
                for f in c["focus"]:
                    if f["focus"]==focus:
                        self._logger.error("focus OK")
                        focus_found = True
                for m in c["modes"]:
                    if m["element_from"]==element_from and all(x in element_to for x in m["element_to"]):
                        self._logger.error("elements OK")
                        element_from_found = True
                        element_to_found = True
        if subject_found==False:
            raise Exception(f"Configuration non valid : sujet '{subject}' non disponible")
        if focus_found==False:
            raise Exception(f"Configuration non valid : focus '{focus}' non disponible pour '{subject}'")
        if element_to_found==False or element_from_found==False:
            raise Exception(f"Configuration non valid : mode {element_from} -> {element_to} non disponible pour '{subject}'")
                        


        
        self._subject = subject
        self._element_from = element_from
        self._element_to = element_to
        self._number = number if number is not None else TrainingHelper._nbItems(subject)
        self._focus = focus
        #Focus utilisé pour tirer les items : le sujet favorites ne tire que parmi les favoris
        self._item_focus = "favorites" if subject == "favorites" else focus

        #Sujets du mix compatibles avec les éléments demandés et disponibles pour l'utilisateur
        #(pour les favoris, un seul kanji suffit : un favori est forcément déjà connu)
        if subject in MIXED_SUBJECTS:
            self._mix_subjects = [
                s for s in MIX_SUBJECTS
                if self._subjectElements(s, element_from, element_to) is not None
                and TrainingHelper._countKnown(self._model, user_id, s, self._item_focus) >= (MIN_ITEMS if s == "kanjis" and subject == "mix" else 1)
            ]
            if not self._mix_subjects:
                raise Exception("Aucun sujet disponible pour ce mode")
            #Favoris : chaque sujet pèse son nombre de favoris, pour que tous les éléments
            #aient la même chance d'être tirés (sinon 1 katakana favori reviendrait sans cesse)
            self._mix_weights = None
            if subject == "favorites":
                self._mix_weights = [
                    TrainingHelper._countKnown(self._model, user_id, s, "favorites") for s in self._mix_subjects
                ]


    @staticmethod
    def _nbItems(subject:str)->int:
        """Nombre de questions d'un sujet : clé `nb_items` de TRAININGCONF, au
        niveau du sujet ou de son bloc `api` (cas du mix)."""
        conf = TRAININGCONF[subject]
        nb_items = conf.get("nb_items", conf.get("api", {}).get("nb_items"))
        if nb_items is None:
            raise Exception(f"Configuration non valid : nb_items manquant pour '{subject}'")
        return nb_items

    def getTraining(self)->dict:
        self._out = {
            "items" : []
        }

        #Ids déjà tirés comme item principal, par sujet (pour éviter les doublons)
        self._used_ids = {}
        #Dernier id tiré par sujet (pour éviter deux fois le même item d'affilée)
        self._last_ids = {}

        for i in range(self._number):
            self._out["items"].append(self._getTrainingItem())

        return self._out

    def _getUniqueItem(self, subject:str, conf:dict)->dict|None:
        """Tire l'item principal d'une question en évitant ceux déjà tirés pour
        ce sujet. Quand tous les éléments disponibles ont été tirés (plus de
        questions que d'éléments), un nouveau cycle commence : les doublons
        deviennent possibles, en évitant si possible de répéter l'item
        précédent."""
        used = self._used_ids.setdefault(subject, [])
        last_id = self._last_ids.get(subject)
        attempts = [used]
        if used:
            #Nouveau cycle : on n'évite plus que le dernier item tiré, puis rien
            attempts += [[last_id], []] if last_id is not None else [[]]

        for avoid_ids in attempts:
            item = self._model.getRandom(
                table=subject,
                user_id=self._user_id,
                focus=self._item_focus,
                avoid_ids=avoid_ids,
                load=conf["item_relations"],
                filters=conf["item_filters"]
            )
            if item is not None:
                break
        else:
            return None

        if avoid_ids is not used:
            used.clear()
        used.append(item["id"])
        self._last_ids[subject] = item["id"]
        return item

    def _getTrainingItem(self)->dict:
        #Finaliser le sujet
        subject = self._subject
        if subject in MIXED_SUBJECTS:
            subject = random.choices(self._mix_subjects, weights=self._mix_weights)[0]

        #Recupérer le configuration à utiliser
        conf = TRAININGCONF[subject]

        #Résoudre char_or_reading selon les modes du sujet
        element_from, element_to = self._subjectElements(subject, self._element_from, self._element_to)

        #Récupérer l'item principal
        subject_item = self._getUniqueItem(subject=subject, conf=conf)
        if subject_item is None:
            raise Exception(f"Aucun élément '{subject}' disponible pour l'utilisateur avec le focus '{self._item_focus}'")

        #Préparer ce qui s'affiche à l'écran pour la question (le texte)
        mode_question = self._getModeFromConf(conf=conf, element_from=element_from, element_to=element_to[0])
        question_text = self._getAttributeValue(
            item=subject_item,
            attribute=mode_question["question.text.attribute"],
            list_item=mode_question["question.text.attribute.listitem"]
        )
        question_reading = self._getAttributeValue(
            item=subject_item,
            attribute=mode_question["question.reading.attribute"],
            list_item=mode_question["question.reading.attribute.listitem"]
        )

        #Préparer la sortie
        out = {
            "entity" : subject,
            "id" : subject_item["id"],
            "text" : question_text,
            "reading" : "",
            "questions" : [],
            #None pour un favori jamais travaillé (aucune ligne user_knowledge)
            "user_knowledge" : (subject_item["user_knowledge"] or {}).get("id")
        }
        if question_reading != question_text:
            out["reading"] = question_reading
        self._addTokens(out, subject_item, mode_question.get("question.tokens.attribute"))

        
        #Préparer les questions
        for elmt_to in element_to:
            mode_answer = self._getModeFromConf(conf=conf, element_from=element_from, element_to=elmt_to)
            q_out = {
                "to" : elmt_to,
                "instructions" : mode_answer["question.instructions"],
                "propositions" : []
            }
            #Note éventuelle à afficher avec la question (ex. mode expérimental)
            if mode_answer.get("question.note"):
                q_out["note"] = mode_answer["question.note"]

            #Mode sans propositions (ex. dessin) : l'application juge elle-même la réponse,
            #on lui fournit donc la réponse attendue
            if not mode_answer.get("propositions", True):
                q_out["answer"] = {
                    "id" : subject_item["id"],
                    "text" : self._getAttributeValue(
                        item=subject_item,
                        attribute=mode_answer["answer.text.attribute"],
                        list_item=mode_answer["answer.text.attribute.listitem"]
                    )
                }
                out["questions"].append(q_out)
                continue

            ids = [subject_item["id"]]
            #Valeurs déjà "prises" côté question et côté réponse : un leurre qui en
            #partage une serait aussi une bonne réponse (ex. ko / kodomo = enfant)
            question_values = self._getAttributeValues(subject_item, mode_answer["question.text.attribute"], mode_answer["question.text.attribute.listitem"])
            answer_values = self._getAttributeValues(subject_item, mode_answer["answer.text.attribute"], mode_answer["answer.text.attribute.listitem"])
            #Éléments écartés car ambigus : ni proposés, ni retirés
            rejected = []
            for i in range(3):
                proposition_item = None
                while len(rejected) < MAX_REJECTED_PROPOSITIONS:
                    #Leurres tirés parmi les éléments connus ; pour les favoris, à défaut,
                    #parmi tous les éléments (un favori peut n'avoir que peu d'éléments connus
                    #de son type, voire aucun pour les kanas)
                    for proposition_focus in (["random", "any"] if self._subject == "favorites" else ["random"]):
                        proposition_item = self._model.getRandom(
                            table=subject,
                            user_id=self._user_id,
                            focus=proposition_focus,
                            avoid_ids=ids + rejected,
                            load=conf["item_relations"],
                            filters=conf["item_filters"]
                        )
                        if proposition_item is not None:
                            break
                    if proposition_item is None:
                        break
                    p_question = self._getAttributeValues(proposition_item, mode_answer["question.text.attribute"], mode_answer["question.text.attribute.listitem"])
                    p_answer = self._getAttributeValues(proposition_item, mode_answer["answer.text.attribute"], mode_answer["answer.text.attribute.listitem"])
                    if not (p_question & question_values) and not (p_answer & answer_values):
                        question_values |= p_question
                        answer_values |= p_answer
                        break
                    rejected.append(proposition_item["id"])
                    proposition_item = None
                #Pas assez d'éléments connus (et non ambigus) pour 3 propositions
                if proposition_item is None:
                    break

                p_out = {
                    "id" : proposition_item["id"],
                    "text" : self._getAttributeValue(
                        item=proposition_item,
                        attribute=mode_answer["answer.text.attribute"],
                        list_item=mode_answer["answer.text.attribute.listitem"]
                    ),
                    "reading" : ""
                }
                reading = self._getAttributeValue(
                    item=proposition_item,
                    attribute=mode_answer["answer.reading.attribute"],
                    list_item=mode_answer["answer.reading.attribute.listitem"]
                )
                if reading != p_out["text"]:
                    p_out["reading"] = reading
                self._addTokens(p_out, proposition_item, mode_answer.get("answer.tokens.attribute"))
                ids.append(proposition_item["id"])
                q_out["propositions"].append(p_out)

            p_out = {
                "id" : subject_item["id"],
                "text" : self._getAttributeValue(
                    item=subject_item,
                    attribute=mode_answer["answer.text.attribute"],
                    list_item=mode_answer["answer.text.attribute.listitem"]
                ),
                "reading" : ""
            }
            reading = self._getAttributeValue(
                item=subject_item,
                attribute=mode_answer["answer.reading.attribute"],
                list_item=mode_answer["answer.reading.attribute.listitem"]
            )
            if reading != p_out["text"]:
                p_out["reading"] = reading
            self._addTokens(p_out, subject_item, mode_answer.get("answer.tokens.attribute"))

            q_out["propositions"].append(p_out)
            random.shuffle(q_out["propositions"])
                    
            out["questions"].append(q_out)

        return out
        


    def _subjectElements(self, subject:str, element_from:str, element_to:list)->tuple|None:
        """
        Éléments (from, to) à utiliser pour une question de `subject` (voir
        `_resolveElements`). Dans le sujet favorites, les hiraganas et katakanas, qui
        n'ont pas de mode "français", sont interrogés sur leur son à la place : leurs
        favoris font ainsi partie du mélange quel que soit le mode choisi.
        """
        conf = TRAININGCONF[subject]
        resolved = self._resolveElements(conf, element_from, element_to)
        if resolved is None and self._subject == "favorites" and subject in KANA_SUBJECTS:
            def swap(element:str)->str:
                return "reading" if element == "french" else element
            resolved = self._resolveElements(conf, swap(element_from), [swap(et) for et in element_to])
        return resolved

    def _resolveElements(self, conf:dict, element_from:str, element_to:list)->tuple|None:
        """
        Remplace char_or_reading par char, ou à défaut reading, selon les modes
        configurés pour le sujet. Retourne None si aucun mode ne correspond.
        """
        def candidates(element:str)->list:
            return ["char", "reading"] if element == "char_or_reading" else [element]

        def has_mode(e_from:str, e_to:str)->bool:
            return any(m["element_from"] == e_from and m["element_to"] == e_to for m in conf["modes"])

        for e_from in candidates(element_from):
            resolved_to = []
            for et in element_to:
                e_to = next((c for c in candidates(et) if has_mode(e_from, c)), None)
                if e_to is None:
                    break
                resolved_to.append(e_to)
            else:
                return e_from, resolved_to
        return None

    def _getModeFromConf(self, conf:dict, element_from:str, element_to:str)->dict:
        for m in conf["modes"]:
            if m["element_from"] == element_from and m["element_to"] == element_to:
                return m
        raise Exception(f"No mode configured from {element_from} to {element_to}")

    def _getAttributeValues(self, item:dict, attribute:str, list_item)->set:
        """Toutes les valeurs normalisées d'un attribut : pour un attribut liste
        (ex. `translations`), toutes ses entrées et pas seulement celle affichée."""
        if attribute is None:
            return set()
        value = item[attribute]
        values = json.loads(value) if list_item is not None and value else [value]
        return {str(v).strip().lower() for v in values if v not in (None, "")}

    @staticmethod
    def _addTokens(out:dict, item:dict, attribute:str|None)->None:
        """Ajoute à `out` la clé `tokens` : éléments du texte affiché (texte +
        lecture, dans l'ordre), pour les furigana côté application. Rien si le
        mode n'en déclare pas (`question.tokens.attribute` /
        `answer.tokens.attribute`) ou si l'élément n'en a pas."""
        if attribute is None:
            return
        rows = [t for t in (item.get(attribute) or []) if t.get("deleted_at") is None]
        if not rows:
            return
        rows.sort(key=lambda t: t["id"])
        out["tokens"] = [{"text": t.get("text") or "", "reading": t.get("reading") or ""} for t in rows]

    def _getAttributeValue(self, item:dict, attribute:str, list_item)->str:
        if attribute is None:
            return ""
        if list_item is None:
            return item[attribute]
        return json.loads(item[attribute])[list_item]
