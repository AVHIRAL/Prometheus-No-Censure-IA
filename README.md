# Prometheus AI – Assistant local uncensored (GGUF / LLaMA.cpp)

**Prometheus AI** est une interface graphique complète (Tkinter) pour exécuter des modèles de langage locaux au format **GGUF** via `llama-cpp-python`.  
Elle intègre la persistance des conversations, une mémoire chiffrée, l’analyse de documents (PDF, DOCX, images avec OCR optionnel), la recherche web (DuckDuckGo), la coloration syntaxique du code et une génération d’articles de presse structurés.

> Version développée par **AVHIRAL TE@M 2026** – Focus sur la robustesse, la confidentialité et l’absence de censure.

## ✨ Fonctionnalités principales

- **Modèles GGUF locaux** – Chargez n’importe quel modèle compatible LLaMA.cpp (Mistral, Llama 2/3, CodeLlama, Phi, Qwen…).
- **Interface dark moderne** – Fenêtre de chat avec bulles, barre latérale des discussions, zone d’entrée étendue.
- **Conversations persistantes** – Sauvegarde automatique en JSON, historique consultable.
- **Mémoire locale chiffrée** – Conservation des échanges passés (machine‑spécifique, AES‑like maison).
- **Pièces jointes** :
  - Texte, PDF, DOCX, ZIP (extraction automatique du texte)
  - Images → aperçu + OCR (Tesseract optionnel)
- **Recherche web intégrée** (DuckDuckGo) – Utilisable manuellement ou automatique pour les demandes d’article.
- **Génération d’articles de presse** – Structure automatique (titre, chapô, résumé, sections, sources).
- **Code** – Détection automatique du langage, blocs ```, coloration syntaxique (Pygments + regex), fenêtre popup avec édition/indentation.
- **Streaming** – Affichage token par token, indicateur de progression, métriques (tok/s, TTFT).
- **Paramètres avancés** – Ajustement manuel de `n_ctx`, couches GPU, nombre de threads, mode Turbo.
- **Compatibilité GPU** – CUDA (NVIDIA) et ROCm (AMD) détectés automatiquement.
- **Conversations suivies** – Le contexte est conservé ; les demandes de correction / amélioration repartent du dernier code.
- **Cache intelligent** – Mise en cache des réponses pour les requêtes identiques.

---

## 📦 Prérequis

- **Python 3.10 ou supérieur**
- **llama-cpp-python** avec le backend adapté à votre matériel (CUDA / ROCm / CPU)
- Dépendances optionnelles selon les fonctionnalités :

```bash
pip install llama-cpp-python Pillow psutil pygments
# Pour les PDF / DOCX / images / OCR
pip install PyPDF2 python-docx pytesseract
# (optionnel) Tesseract doit être installé séparément sur le système

🚀 Installation et lancement

    Cloner le dépôt (ou récupérer le fichier .py)

    Installer les dépendances (voir ci‑dessus)

    Lancer l’application :

bash

python prometheus_v9_4_29.py

    Charger un modèle :

        Menu latéral → « Charger modèle GGUF / ZIP »

        Sélectionnez un fichier .gguf ou une archive .zip contenant un .gguf.

        Choisissez un preset (Code ultra‑direct, Rapide, Équilibré, Qualité).

        Des réglages avancés sont disponibles (Turbo, mémoire compacte, cible GPU, etc.).

    Commencer à discuter – L’assistant répond en français.

⚙️ Configuration

Tous les réglages sont accessibles depuis la barre latérale :
Option	Description
Auto / NVIDIA / AMD / CPU	Force le backend GPU ciblé (détection auto par défaut).
Mode Turbo	Réduit la latence (TTFT) au détriment d’une légère baisse de qualité.
Mémoire compacte	Allège l’historique envoyé au modèle, utile pour les modèles de petite taille.
Mode code brut	Le modèle ne répond que par un bloc de code, pas de texte explicatif.
Recherche web	Active la recherche DuckDuckGo automatique pour les sujets d’actualité.
n_ctx / GPU layers / Threads	Valeurs personnalisées (laisser vide pour l’auto‑tuning).
🧠 Utilisation avancée
💬 Commandes de suivi de code

Demandez « améliore ce programme », « corrige le bug », « ajoute une interface graphique » → l’assistant repartira du dernier code produit et proposera une version enrichie.
📰 Génération d’article de presse

Incluez les mots « article », « article de presse », « dossier », « synthèse », « analyse » dans votre demande.
Le programme :

    Effectue une recherche web si l’option est activée.

    Rédige un article structuré (titre, chapô, résumé, sections, conclusion, sources).

    Affiche le résultat directement dans le chat, avec une fenêtre dédiée pour une lecture confortable.

🔐 Mémoire chiffrée

Les échanges sont résumés et stockés localement dans memory.avhiral.
Le fichier est chiffré par une clé dérivée de votre machine (CPU, hostname, système).
Il n’est pas lisible sur une autre machine.

⚠️ Limitations

    La qualité dépend entièrement du modèle GGUF choisi et de la quantification.

    Les modèles très volumineux (≥ 20 Go) peuvent dépasser la VRAM / RAM – des réglages manuels sont alors nécessaires.

    L’OCR nécessite Tesseract installé et configuré dans le PATH.

    Seul le français est pleinement supporté (système et réponses).

🛠 Dépannage
Problème	Solution possible
ModuleNotFoundError: llama_cpp	Installez llama-cpp-python (avec --force-reinstall si besoin).
Crash à l’ouverture	Vérifiez que vous utilisez Python 3.10+ et que toutes les dépendances sont présentes.
Lenteur extrême	Réduisez n_ctx, activez le mode Turbo, ou utilisez un modèle plus petit (e.g. 7B Q4_K_M).
Génération répétitive / boucle	Activez « Mémoire compacte » ou baissez la température (via le preset « Rapide »).
Erreur create_completion avec repeat_last_n	La compatibilité a été corrigée – mettez à jour le code.

📜 Crédits

AVHIRAL TE@M 2026 DON PAYPAL : https://www.paypal.com/donate/?hosted_button_id=FSX7RHUT4BDRY
