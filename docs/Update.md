**Je te conseille de commencer par la qualité des réponses et la visibilité du travail des agents.** D’après le fonctionnement décrit dans ton projet, voici mes priorités :

1. **Mesurer si les agents apportent une amélioration**
   
   Prépare 30 questions sur tes documents, avec les réponses et les passages attendus. Compare ton RAG simple avec ton équipe d’agents : exactitude, sources correctes, temps de réponse et nombre d’appels au modèle. Tu as déjà des outils d’évaluation à enrichir.

2. **Améliorer la lecture des documents**
   
   Ton projet indique un découpage par caractères et l’absence d’OCR. Je privilégierais un découpage respectant les paragraphes et les titres, la conservation des pages, puis l’OCR si tu utilises des PDF scannés. **Un passage mal extrait ou coupé prive les agents des bonnes informations.**

3. **Rendre les réponses facilement vérifiables**
   
   Pour chaque citation, permettre d’ouvrir le document à la bonne page et de voir l’extrait utilisé. Tester aussi les questions dont la réponse est absente : l’application doit savoir dire « je n’ai pas trouvé ».

4. **Afficher la progression en direct**
   
   Aujourd’hui, les échanges des agents sont affichés après la réponse. Montrer « recherche des passages », « rédaction », puis « vérification » aiderait à comprendre l’attente. Affiche les actions et les résultats utiles. LangGraph permet de diffuser des mises à jour de progression. [Documentation LangGraph](https://docs.langchain.com/oss/javascript/langgraph/thinking-in-langgraph)

5. **Mieux gérer les demandes ambiguës**
   
   Exemple : « Compare les résultats » → demander « Quels documents et quelle période ? ». Ton chercheur peut déjà demander une clarification ; je renforcerais la reprise de la tâche après la réponse de l’utilisateur.

**Mon premier chantier serait le jeu de 30 questions de référence.** Il permettra de choisir les améliorations suivantes sur des résultats concrets et de vérifier leur effet.