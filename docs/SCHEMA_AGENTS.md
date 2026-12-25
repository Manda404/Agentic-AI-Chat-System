# Schéma de l'équipe d'agents (mode `team`)

```
                        TA QUESTION
                             │
                             ▼
                   ┌───────────────────┐   trop floue
                   │  1. CHEF D'ÉQUIPE │──────────────► te demande
                   │ découpe en 1 à 3  │                une précision
                   │  sous-questions   │
                   └─────────┬─────────┘
            ┌────────────────┼────────────────┐
            ▼                ▼                ▼
     ┌────────────┐   ┌────────────┐   ┌────────────┐
 ┌──►│2. CHERCHEUR│   │2. CHERCHEUR│   │2. CHERCHEUR│   en même temps,
 │   │  partie 1  │   │  partie 2  │   │  partie 3  │   chacun sur tes
 │   └──────┬─────┘   └──────┬─────┘   └──────┬─────┘   documents OU le web
 │          └────────────────┼────────────────┘
 │                           ▼
 │  partie non      ┌───────────────────┐
 ├──────────────────│     3. JUGE       │  (sauté s'il n'y a
 │  prouvée         │ chaque partie est │   qu'une seule partie)
 │                  │  elle prouvée ?   │
 │                  └─────────┬─────────┘
 │                            ▼
 │                  ┌───────────────────┐
 │                  │   4. RÉDACTEUR    │◄─────┐
 │                  │ écrit avec sources│      │
 │                  └─────────┬─────────┘      │ phrase
 │                            ▼                │ à corriger
 │  preuve          ┌───────────────────┐      │ (une fois)
 └──────────────────│  5. ÉVALUATEUR    │──────┘
    manquante       │ vérifie chaque    │
                    │      phrase       │
                    └─────────┬─────────┘
                              ▼
                    ┌───────────────────┐
                    │ CONTRÔLES DU CODE │  citations, secrets
                    └─────────┬─────────┘
                              ▼
                RÉPONSE avec sources, ou refus
                   si ce n'est pas prouvé
```