# Spyke — Spécification complète de l’analyse de match et du système de statistiques

> **Version des calculs de référence :** `2026.1`  
> **Sources couvertes :** Feuilles de match électroniques FFVB (`FDME`) + Calendriers / Référentiels FFVB (`entities`, `clubs`, `competitions`, `pools`, `teams`, `venues`, `persons`).

---

## 1. Principes directeurs et périmètre de certitude

Une feuille de match électronique FFVB (FDME) ne contient pas de statistiques individuelles d’attaque, de bloc ou de réception comme une saisie DataVolley. En revanche, elle enregistre de façon **déterministe et exhaustive** la structure du match, les formations de départ I–VI, les remplacements avec scores exacts, les temps-morts avec scores exacts, les sanctions, et **l’ordre précis des tours au service** (score de sortie de chaque rotation au service).

### 1.1 Ce qui est connu avec 100 % de certitude depuis la FDME + Calendrier

- **Identité & contexte :** date, heure prévue, heures réelles de début/fin, durée totale et par set, salle, ville, entité organisatrice, compétition, poule, division, catégorie d’âge, genre, format (`6x6`, `4x4`, etc.), journée, forfait / pénalité / exempt.
- **Effectifs & officiels :** liste des joueurs inscrits (numéro de maillot, licence, capitaine, libéro), staff technique (`EA`, `EB`, `EC`, `ME`, `SO`), corps arbitral (`1er`, `2ème`, `Marqueur`, `Marqueur assistant`, `Responsable de salle`, `Juge de ligne`).
- **Par set (1 à 5) :**
  - Équipe servant en premier (`S` vs `R`, présence du `X` en position I du receveur).
  - Formation de départ I à VI (ou I à IV en `4x4`).
  - Score cumulé de l’équipe à la **fin de chaque tour de service** dans l’ordre des rotations (`services[pos]`), ainsi que la **position finale de service** (cercle sur le dernier point).
  - Score exact au changement de terrain lors du set décisif (`Pts X:Y`).
  - Tous les **remplacements** : joueur entrant, joueur sortant, position I–VI, score exact d’entrée et (si refermé) de sortie.
  - Tous les **temps-morts** : score exact au moment de la demande.
  - Toutes les **sanctions** (`A` avertissement, `P` pénalité, `E` expulsion, `D` disqualification), set, côté, joueur/officiel et score exact.

### 1.2 Ce qui n’est PAS observable avec certitude (exclu des statistiques)

Pour garantir la rigueur scientifique des données :
- Pas de distinction entre *ace*, *faute adverse* ou *point gagné en rallye* sur un point au service (on mesure des **points gagnés au service / break points** et des **séries au service**, pas des aces).
- Pas de temps de jeu exact ni de points marqués par un **libéro** (le libéro n’apparaît pas dans les remplacements officiels de la FDME). On sait seulement s’il était inscrit comme libéro sur la feuille de match.
- Pas d’attribution individuelle d’attaque, contre ou réception.

---

## 2. Reconstruction exacte du déroulé d’un set et du match

À partir de `first_serving_side`, `services[1..6]`, `formation`, `replacements`, `timeouts`, `sanctions` et `court_switch_score`, Spyke reconstruit la **chronologie exacte tour par tour** (`SetTimeline`) :

1. **Ordre des rotations :**
   - L’équipe qui sert en premier (`S`) débute par la position `1`, puis `2 → 3 → 4 → 5 → 6 → 1...`
   - L’équipe qui reçoit (`R`, `had_initial_x = True`) effectue son premier side-out avant de servir et débute donc son 1er service en position `2`, puis `3 → 4 → 5 → 6 → 1...`
   - En format `4x4` (4 titulaires sur la feuille), la FDME continue de remplir les 6 colonnes de la grille par tour chronologique : le serveur réel correspond à la position cyclée modulo 4 (`((turn_index) % 4) + 1`).
2. **Enchaînement alterné des tours (`ServiceTurn`) :**
   - Tour 0 (premier serveur) : démarre à `(0, 0)` et se termine au score `s_0` de son équipe. Points au service (break points) = `s_0 - 0`.
   - Chaque changement de service suivant (side-out gagné par l’équipe receveuse) donne immédiatement **+1 point** de side-out à l’équipe qui récupère le service (`start_score = prev_score + 1`).
   - Les points marqués sur son propre service pendant ce tour sont : `break_points = end_score - start_score`.
   - Nombre de services tentés sur le tour = `break_points + (0 si dernier tour gagnant du set, sinon 1 faute/side-out adverse)`.
3. **Résolution dynamique du serveur réel (remplacements) :**
   - Chaque remplacement `(player_in, player_out, position, team_score, opponent_score)` est placé sur la timeline selon le score cumulé `(team_score + opponent_score)` et met à jour le joueur actif occupant la position `position` pour tous les tours de service ultérieurs.
   - Le serveur exact de chaque `ServiceTurn` est ainsi identifié même lorsqu’un remplaçant entre en jeu en cours de set.
4. **Placement des temps-morts et sanctions :**
   - Chaque temps-mort `(team_score, opponent_score)` est rattaché au tour de service actif à ce score précis, ce qui permet de mesurer son **efficacité tactique** (l’adversaire a-t-il perdu le service immédiatement sur le point suivant le temps-mort ? Combien de points adverses ont suivi le temps-mort ?).
5. **Validation et indice de fiabilité (`timeline_valid`) :**
   - L’algorithme vérifie la monotonie des scores, la consommation complète des tours et la correspondance exacte avec le score final du set. En cas d’anomalie de saisie manuelle FFVB (rare, ~1 % en 6x6), la timeline est marquée `timeline_valid = False` avec `warnings` explicites afin de ne jamais fausser les agrégats exigeant une séquence exacte.

### Métriques fondamentales issues de la théorie du volley (valables pour Set / Match / Saison / Carrière)

Soit pour une équipe sur un set/match valide :
- $T_{\text{srv}}$ = nombre de tours au service, $L_{\text{srv}}$ = nombre de pertes de service ($T_{\text{srv}} - 1$ si l’équipe a gagné le set sur son service, sinon $T_{\text{srv}}$).
- $BP = \sum \text{break\_points}$ = points marqués **sur son propre service**.
- $N_{\text{srv}} = BP + L_{\text{srv}}$ = nombre total de **services effectués**.
- $SO_{\text{gagnés}}$ = nombre de side-outs remportés (= nombre de tours de service obtenus après réception, hors tout premier tour si serveur initial).
- $N_{\text{rec}}$ = nombre total de **ballons reçus** (= nombre de services effectués par l’adversaire).

On en déduit avec **certitude mathématique** :
- **Break Point % (`BP%`)** : $\frac{BP}{N_{\text{srv}}}$ — efficacité offensive/défensive sur propre service.
- **Side-Out Rally % (`SO_rally%`)** : $\frac{SO_{\text{gagnés}}}{N_{\text{rec}}} = 1 - BP\%_{\text{adv}}$ — part des échanges remportés en réception.
- **Side-Out Immédiat / First-Ball Side-Out (`FBSO%` / `SO%`)** : $\frac{\text{tours adverses à } 0 \text{ break point}}{T_{\text{srv, adv}}}$ — capacité à reprendre le service dès le premier ballon sans encaisser de série.

---

## 3. Catalogue complet des statistiques retenues par sujet

### 3.1 Analyse d’un Set (`set_statistics`)

| Code | Nom | Définition / Formule | Intérêt volley |
|---|---|---|---|
| `score_home`, `score_away` | Score final | Points finaux domicile / extérieur | Issue du set |
| `point_diff` | Écart de points | `score_home - score_away` | Domination / set serré (`abs <= 2`, prolongations `max > 25` ou `> 15` au 5e) |
| `duration_minutes` | Durée du set | Durée en minutes | Intensité temporelle |
| `points_per_minute` | Rythme de jeu | `(score_home + score_away) / duration_minutes` | Tempo du set |
| `first_serving_side` | 1er serveur | `HOME` ou `AWAY` | Contexte tactique du départ |
| `court_switch_score` | Score au changement | Score `(home, away)` au pt 8 (set décisif) | Avantage à mi-tie-break |
| `total_rallies` | Échanges joués | `score_home + score_away` (ou somme services) | Volume réel du set |
| `service_turns_{side}` | Tours au service | Nb de rotations passées au service | Rotation moyenne |
| `serves_attempted_{side}` | Services effectués | `BP + service_losses` | Volume réel au service |
| `break_points_{side}` | Points au service | Somme des `break_points` sur propres services | Production sur service |
| `break_point_pct_{side}` | `BP%` | `break_points / serves_attempted` | Efficacité au service |
| `sideouts_earned_{side}` | Side-outs gagnés | Réceptions converties en reprise de service | Solidité en réception |
| `immediate_sideout_pct_{side}` | `FBSO%` (Side-Out immédiat) | Tours adverses stoppés à `0` BP / tours adverses | Capacité à casser la série d’entrée |
| `sideout_rally_pct_{side}` | `SO%` (par échange) | `sideouts_earned / opp_serves_attempted` | Efficacité globale en réception |
| `max_service_run_{side}` | Plus longue série | Max `break_points` (ou pts consécutifs) sur un tour | Temps fort / serveur dominant |
| `runs_3_plus_{side}`, `runs_5_plus_{side}` | Séries notables | Nb de tours avec `>= 3` et `>= 5` break points | Capacité à creuser l’écart |
| `rotation_stats_{side}` | Bilan P1..P6 | Pour chaque rotation 1..6 : tours, BP, max run, BP/tour | Identifier les rotations fortes / bloquées |
| `max_lead_{side}` | Avance maximale | Plus grand écart positif atteint dans le set | Contrôle du set |
| `max_deficit_overcome` | Remontée maximale | Plus grand déficit subi par le vainqueur du set | Résilience mentale / comeback |
| `lead_changes` | Changements de leader | Nb de fois où l’équipe en tête change | Indécision du set |
| `ties_count` | Égalités | Nb de tours où `score_home == score_away` (> 0-0) | Tension du set |
| `money_time_winner` | Efficacité fin de set | Points marqués à partir de 20 pts (ou 12 au set 5) | Gestion de fin de set |
| `timeouts_called_{side}` | Temps-morts pris | Nombre de TM | Gestion tactique |
| `timeouts_effective_{side}` | TM efficaces | TM après lesquels l’adversaire marque 0 pt supplémentaire sur ce tour | Impact réel du coaching |
| `substitutions_{side}` | Remplacements | Nb de changements (et nb refermés) | Utilisation du banc |
| `timeline` | Séquence chronologique | Liste ordonnée des `ServiceTurn` + événements | Base de visualisation graphique (score courbe) |

### 3.2 Analyse d’un Match (`match_statistics` & `team_match_statistics`)

Agrégation et analyse transversale sur l’ensemble des sets du match :
- **Résultat & format :** score en sets, points totaux, ratio points (`PF / PA`), ratio sets, durée totale, durée moyenne par set, statut (`PLAYED`, `FORFEIT`, `PENALTY`), victoire nette (`3-0`, `3-1`), victoire/défaite au tie-break (`3-2` / `2-3`), comeback match (mené `0-2` ou `1-2` et vainqueur).
- **Performance au service & réception (par équipe) :** total tours de service, total services tentés, total break points, `BP%`, `SO_rally%`, `FBSO%`, plus longue série du match, nb de séries `>= 3` et `>= 5`, % de sets commencés au service.
- **Performance par rotation (P1..P6) sur le match :** break points, tours et efficacité par rotation de départ.
- **Dynamique & mental :** total changements de leader, avance max du match, plus grosse remontée de set, nb de sets serrés (écart $\le 2$ pts), points en money-time (`>= 20`), % de sets gagnés après avoir été mené de 4+ pts.
- **Coaching & discipline :** total TM demandés, TM efficaces (`%`), total remplacements, remplacements fermés, nb de joueurs utilisés (sur feuille / ayant joué), sanctions (`A`, `P`, `E`, `D`).

### 3.3 Joueur (`Player` — Match / Saison / Carrière)

| Catégorie | Métriques | Match | Saison | Carrière |
|---|---|---|---|---|
| **Participation** | `matches_listed` (feuilles), `matches_played` (titulaire ou entré), `matches_dnp` (sur feuille sans jouer), `sets_started`, `sets_subbed_in`, `sets_played`, `sets_completed` (titulaire non sorti), `captain_matches`, `libero_matches` | ✓ | ✓ | ✓ |
| **Résultats collectifs** | `wins`, `losses`, `win_pct`, `sets_won_when_started`, `sets_lost_when_started`, `set_win_pct_when_started`, `team_point_diff_when_started` (+/- sur les sets débutés) | ✓ | ✓ | ✓ |
| **Service (FDME exact)** | `service_turns`, `serves_attempted`, `points_won_serving` (break points), `break_point_pct` (`BP%`), `avg_bp_per_turn`, `avg_bp_per_set`, `max_service_run`, `runs_3_plus`, `runs_5_plus`, `zero_point_turns`, `zero_point_turn_pct` | ✓ | ✓ | ✓ |
| **Positions & Rôle** | `starting_positions` (répartition I..VI), `primary_position` (poste de départ le plus fréquent), `sub_in_count`, `sub_out_count`, `closed_sub_count` | ✓ | ✓ | ✓ |
| **Discipline** | `sanctions_count`, détail `A` / `P` / `E` / `D` | ✓ | ✓ | ✓ |
| **Longitudinal** | `seasons_played`, `teams_count`, `clubs_count`, `divisions_played`, évolution par saison et par équipe/poule | — | par équipe + agrégé | ✓ |

### 3.4 Équipe (`TeamSeason` sur une saison / `Team` multi-saisons)

- **Classement & résultats :** `matches_played`, `wins`, `losses`, `forfeits`, `penalties`, `ranking_points` (barème FFVB 3/2/1/0), `win_pct`, répartition exacte des scores (`3-0`, `3-1`, `3-2`, `2-3`, `1-3`, `0-3`).
- **Splits contextuels :** bilan **Domicile** (`V/D`), bilan **Extérieur** (`V/D`), bilan **Tie-break (5e set)**, bilan **sets serrés** (écart $\le 2$ pts), **comebacks** (sets remportés après retard $\ge 4$ pts, matchs gagnés après retard `0-1` / `0-2`).
- **Sets & Points :** `sets_won`, `sets_lost`, `set_ratio`, `points_for`, `points_against`, `point_diff`, `point_ratio`, moyenne de points marqués/encaissés par set, durée moyenne d’un match et d’un set.
- **Profil tactique Service/Réception :** `BP%`, `SO_rally%`, `FBSO%`, `max_service_run`, `runs_3_plus`, `runs_5_plus`, **profil des 6 rotations P1..P6** (force au service de chaque rotation).
- **Effectif & Gestion :** `unique_players_listed`, `unique_players_used`, `avg_players_per_match`, `timeouts_per_set`, `timeout_efficiency_pct`, `subs_per_set`, `sanctions_total`, **forme / séries** (`current_streak`, `best_win_streak`).

### 3.5 Coach / Staff (`Coach` — Match / Saison / Carrière)

Identifié par `person_id` et ventilé par rôle (`EA`, `EB`, `EC`, `ME`, `SO`) :
- **Volumétrie & Palmarès :** matchs dirigés (`matches_coached`), matchs comme entraîneur principal (`EA`), saisons, équipes et clubs coachés.
- **Résultats :** `wins`, `losses`, `win_pct`, `sets_won`, `sets_lost`, `set_ratio`, bilan Domicile / Extérieur, bilan en **tie-break (5e set)** (indicateur clé de coaching sous pression).
- **Tactique & Gestion de match :**
  - `timeouts_called`, `timeouts_per_set`, **`timeout_efficiency_pct`** (% de temps-morts provoquant un side-out immédiat sur le service adverse), score moyen de l’équipe et de l’adversaire au moment des TM.
  - `substitutions_made`, `subs_per_set`, `closed_subs_pct` (double changement / retour tactique des titulaires).
  - `unique_players_used`, rotation moyenne de l’effectif.
- **Discipline :** sanctions personnelles et sanctions d’équipe sous sa direction.

### 3.6 Arbitre / Officiel (`Referee` — Match / Saison / Carrière)

Identifié par `person_id` et ventilé par rôle (`1er`, `2ème`, `Marqueur`, `Marqueur assistant`, `Responsable de salle`, `Juge de ligne`) :
- **Activité :** total matchs officiés, répartition par rôle, saisons, entités/compétitions/divisions arbitrées.
- **Physionomie des matchs officiés :** durée moyenne d’un match, durée moyenne d’un set, proportion de matchs en 5 sets, nombre moyen de points par match, % de victoires à domicile sur ses matchs.
- **Discipline & Contrôle :** total sanctions distribuées (`A`, `P`, `E`, `D`) et moyenne par match, temps-morts gérés, matchs avec remarques ou pénalités.

### 3.7 Club (`Club` — Saison & Carrière / Multi-saisons)

- **Structure :** nombre d’équipes engagées (`teams_count`), répartition par catégorie (`SENIOR`, `M21`..`M11`, `VETERAN`), genre (`MASCULIN`, `FEMININ`, `MIXTE`) et échelon/division.
- **Effectif du club :** nombre de joueurs uniques alignés, nombre de coachs distincts, joueurs multi-équipes (jouant dans 2+ équipes du club sur la saison).
- **Performance sportive :** matchs joués, V/D, `win_pct`, sets gagnés/perdus, points marqués/encaissés, bilan domicile vs extérieur, taux de victoire en tie-break, taux de forfaits (`forfeits_pct`), `BP%` et `FBSO%` moyens du club.
- **Dynamique historique :** bilan agrégé multi-saisons + évolution saison par saison.

### 3.8 Poule (`Pool`), Compétition (`Competition`), Entité (`Entity`) & Saison (`Season`)

- **Volumétrie & Couverture :** nb d’équipes, nb de clubs, nb de matchs programmés / joués / forfaits / exempts, taux de couverture FDME (`fdme_coverage_pct`), nb de joueurs et coachs uniques.
- **Physionomie & Compétitivité :**
  - Distribution des scores (`3-0`, `3-1`, `3-2`, ou `2-0`/`2-1` en 2 sets gagnants).
  - Taux de tie-breaks (`tiebreak_pct`), durée moyenne de match et de set.
  - Indice d’équilibre : écart moyen de points par set, % de sets serrés (`diff <= 2` ou prolongations `> 25`), % de victoires à domicile (`home_win_pct`).
- **Benchmarks volley :** `BP%` moyen de la poule/division, `SO_rally%` moyen, `FBSO%` moyen, plus longue série de la poule/compétition, moyennes de TM et remplacements par set, total sanctions.
- **Classements & Leaders :** classement officiel de la poule + top serveurs (break points, `BP%`, série max), top équipes (classement, `BP%`, `FBSO%`, tie-breaks).

---

## 4. Architecture de gestion des statistiques (Fixes vs Évolutives)

Le système distingue **deux cycles de vie radicalement différents** afin de garantir à la fois l’**exactitude absolue** et des **temps de réponse < 10 ms** dans l’interface centralisée (API / Web / CLI).

```text
  [Faits canoniques : Match, MatchSet, MatchSetTeam, Sub, Timeout, Player, Coach, Referee]
                                         │
                    1. ANALYSE UNITAIRE IMMUABLE (Match / Set)
                       (déterministe, rejouable, versionnée)
                                         ▼
        ┌────────────────────────────────────────────────────────────────┐
        │ match_statistics · team_match_statistics · player_match_stats  │
        └────────────────────────────────────────────────────────────────┘
                                         │
              2. AGRÉGATION ÉVOLUTIVE PAR PÉRIMÈTRE ("Dirty Scopes")
                 (ne ré-analyse jamais les PDFs ; agrège les faits match)
                                         ▼
        ┌────────────────────────────────────────────────────────────────┐
        │ SAISON : player_season_stats · team_season_stats ·             │
        │          coach_season_stats · referee_season_stats ·           │
        │          club_season_stats · pool_statistics ·                 │
        │          competition_statistics · entity_statistics            │
        ├────────────────────────────────────────────────────────────────┤
        │ CARRIÈRE : player_career_stats · coach_career_stats ·          │
        │            referee_career_stats · club_statistics              │
        └────────────────────────────────────────────────────────────────┘
```

### 4.1 Statistiques fixes (niveau Match & Set)

- **Nature :** dès qu’un match est `PLAYED` avec sa FDME, ses données ne changent plus (sauf ré-import de feuille corrigée ou montée de version `statistics_version`).
- **Stockage :**
  - `match_statistics` : analyse globale du match + résumé des sets + indicateur `timeline_valid` + `statistics_version`.
  - `team_match_statistics` : stats collectives par match et par équipe (`break_points`, `serves_attempted`, `sideouts_earned`, `immediate_sideouts`, `max_service_run`, rotations P1..P6, efficacité TM, remplacements).
  - `player_match_statistics` : stats individuelles par match (titularisations, entrées, `service_turns`, `points_won_serving`, `max_service_run`, `BP%`, positions de départ, sanctions).
- **Pourquoi ce choix :** reconstruire l’ordre des services et les rotations pour 10 000+ matchs prend ~1-2 s en Python, mais serait coûteux à recalculer à chaque affichage web/API. En stockant ces faits atomiques dérivés une fois pour toutes, toute fiche match est servie en **1 requête indexée (< 2 ms)**.

### 4.2 Statistiques évolutives (Saison en cours, Poule, Compétition, Carrière)

- **Nature :** chaque semaine d’import ajoute de nouveaux matchs à la saison en cours.
- **Stratégie de mise à jour hybride (Incrémental ciblé + Rebuild rapide) :**
  1. **Recalcul incrémental par *dirty scopes* (`recompute_incremental(match_ids)`) :**
     - Lorsqu’un lot de $k$ matchs nouveaux/modifiés arrive, on ne calcule l’analyse unitaire (`MatchAnalyzer`) **que** pour ces $k$ matchs.
     - On collecte ensuite l’ensemble minimal des identifiants impactés (*dirty scopes*) : `team_season_ids`, `person_ids` (joueurs + coachs + arbitres), `club_ids`, `pool_ids`, `competition_ids`, `entity_ids`, `season_ids`.
     - Pour chacun de ces périmètres uniquement, les tables agrégées (`*_season_statistics`, `*_career_statistics`, `pool_statistics`, etc.) sont mises à jour **directement par agrégation SQL/Python des lignes `*_match_statistics` et `match` déjà stockées** (aucun re-parsing PDF, aucun retraitement des autres matchs !).
  2. **Rebuild complet déterministe (`recompute_all`) :**
     - Lors d’un changement de version d’algorithme (`STATISTICS_VERSION`), une commande unique (`spyke stats compute`) recalcule toutes les tables en une passe en quelques secondes (< 2 s pour 1 100+ matchs).
  3. **Requêtes ad-hoc filtrées à la volée :**
     - Pour les filtres dynamiques non pré-matérialisés (ex. *« stats d’un joueur sur les 5 derniers matchs »*, *« stats à l’extérieur contre le top 4 »*), les requêtes interrogent directement `player_match_statistics` / `team_match_statistics` via leurs index composites (`(person_id, match_id)`, `(team_season_id, match_id)`).

### 4.3 Stockage hybride : colonnes SQL typées + JSON `metrics`

Chaque table statistique combine :
- **Des colonnes SQL fortement typées et indexées** pour les métriques de tri/filtrage/classement les plus fréquentes (`wins`, `losses`, `points_won_serving`, `max_service_run`, `break_points`, `matches_played`, `statistics_version`, `computed_at`).
- **Une colonne `metrics` (JSON)** contenant les ventilations riches (détail par set, rotations P1..P6, distribution des scores `3-0`/`3-1`/`3-2`, split domicile/extérieur, timeline complète du match, leaders).
- Ce modèle évite d’avoir 60+ colonnes par table tout en garantissant des tris SQL natifs instantanés sur les classements et leaderboards.
