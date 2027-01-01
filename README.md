<img src="static/vision-aigent-192.png" alt="VISION AIgent" width="96" height="96">

# VISION AIgent

**An AI that acts, not only chats.** VISION AIgent is a personal AI agent that runs on your own computer and opens in its own app window or in your browser. It works with cloud models such as DeepSeek, Google Gemini, xAI Grok and other compatible services, as well as local models through LM Studio, Jan and other compatible local servers.

**Product page:** [tomorrowdynamics.com/vision-aigent.html](https://tomorrowdynamics.com/vision-aigent.html) · [Български](#български)

This repository contains the open-source core (Free edition). The live animated face is part of **VISION AIgent Pro** and is not included here.

© 2026 Сашо Ламбрев Николов — VISION AIgent

## Features

- **Agent tools:** Vision can perform tasks with tools and skills, with your approval for actions that need it.
- **Choice of AI:** connect several cloud and local providers and manage their keys in the **🔑 API keys** panel.
- **Conversations:** streaming answers, a Stop button, image input, conversation summaries and context modes.
- **Memory:** persistent memory stored on your computer, with controls to view and manage it.
- **Plugins (MCP):** connect external tools, including GitHub and browser plugins.
- **Voice and messaging:** spoken answers, dictation, microphone selection, real-time conversation mode and optional Telegram integration.
- **Incognito chats:** plain chat without memory or instructions.
- **44 interface languages:** includes right-to-left languages. Translations are machine-generated.
- **Distinct personality:** a curious, constructive and friendly assistant.
- **Crystal face:** an original, semi-transparent still image behind the conversation, adjustable from 25% to 80% (40% by default).

## Free and Pro

| | Free | Pro (one-time $9.70) |
|---|---|---|
| All core chat and agent features | ✔ | ✔ |
| Crystal face behind the text | ✔ still | ✔ animated |
| Breathing, blinking and gaze following the mouse | — | ✔ |
| Lip synchronization with speech | — | ✔ |
| Glowing golden stone and neural filaments | — | ✔ |
| License | GNU AGPL-3.0 | Proprietary (EULA) |

Pro is a separate module and is not distributed in this repository. When the Pro module is available, the animated face can be used during a 24-hour trial starting at first launch. After that, the face remains still until Pro is activated in Settings → **Pro key**. The license key is stored only on your computer. Without internet, an activated Pro license continues to work for up to 14 days after the last successful check.

[Buy VISION AIgent Pro — $9.70](https://buy.polar.sh/polar_cl_YAaMU7pdYhQojApQJ8LDRA8qdigfXgrHWsFeb00nGv1). VISION AIgent Pro is sold through [Polar](https://polar.sh/), the merchant of record, which handles payments and VAT. Each key allows up to 3 active computers. Buyers find their key in the Polar customer portal. Support: [support@tomorrowdynamics.com](mailto:support@tomorrowdynamics.com).

## Getting started

Requires **Python 3.10+**.

```bash
git clone https://github.com/teofiliuss/vision-aigent.git
cd vision-aigent
pip install -r requirements.txt
cp config.example.json config.json
cp agent-config.example.json agent-config.json
python start_chat.py
```

You can also download the source archive from [Releases](https://github.com/teofiliuss/vision-aigent/releases). On Windows PowerShell, use `Copy-Item config.example.json config.json` and `Copy-Item agent-config.example.json agent-config.json` to create the configuration files.

If the app window does not open, visit http://127.0.0.1:8800/ and enter your keys in **🔑 API keys**, or connect a local model. Keep your personal configuration, API keys and conversations out of version control; the included `.gitignore` excludes these files.

## Distributed edition

This edition does not include edge-tts or ddgs search. Speech uses ElevenLabs with your own key, or the browser voice. The YouTube plugin is off by default and is optional.

## Your name

Open **Settings** and enter **Your name** if you want Vision to address you by name. This is optional and empty by default; when empty, Vision addresses you neutrally. You can also set "user_name" in config.json; a value saved in Settings takes priority. The name is stored only on your computer and is not included in incognito prompts. The header shows your configured computer name or this computer's hostname.

## Updates

The app checks [GitHub Releases](https://github.com/teofiliuss/vision-aigent/releases) and shows a notice when a new version exists. It updates only when you press **Update now**. A backup is made first, and chats, memory and settings are not touched. See [CHANGELOG.md](CHANGELOG.md) for release history.

## Feedback

Use the built-in feedback form or open an [issue](https://github.com/teofiliuss/vision-aigent/issues). You can also contact support at [support@tomorrowdynamics.com](mailto:support@tomorrowdynamics.com). Please do not include API keys or private conversations in public reports.

## License and authorship

The core is licensed under [GNU AGPL-3.0](LICENSE), with the [additional permission in LICENSE-EXCEPTION.md](LICENSE-EXCEPTION.md) for loading the separate VISION AIgent Pro module. Third-party components are listed in [NOTICE](NOTICE).

VISION AIgent was first created on **23 December 2026**. This public repository starts with the cleaned 1.2.1 release as a single initial commit. "VISION AIgent" (Bulgarian: "ВИЖЪН AIGENT") is the product name of Sasho Lambrev Nikolov. The Vision face is an original design.

---

## Български

**ВИЖЪН AIGENT (VISION AIgent)** е личен ИИ агент, който работи на вашия компютър. Свързва се с облачни модели (DeepSeek, Google Gemini, xAI Grok и други съвместими услуги) и с локални модели през LM Studio и Jan. Поддържа инструменти, памет, умения, MCP плъгини, гласов разговор, Telegram, инкогнито разговори и 44 езика.

Подробности: [tomorrowdynamics.com/vision-aigent.html](https://tomorrowdynamics.com/vision-aigent.html).

Това хранилище съдържа безплатната основна част с неподвижно кристално лице. **Живото анимирано лице е част от VISION AIgent Pro** и не е включено тук.

[Купи VISION AIgent Pro — 9,70 $](https://buy.polar.sh/polar_cl_YAaMU7pdYhQojApQJ8LDRA8qdigfXgrHWsFeb00nGv1). VISION AIgent Pro се продава чрез [Polar](https://polar.sh/), който е официалният продавач (merchant of record) и обработва плащанията и ДДС. Всеки ключ позволява до 3 активни компютъра. Поддръжка: [support@tomorrowdynamics.com](mailto:support@tomorrowdynamics.com).

За инсталиране е нужен **Python 3.10+**. Изпълнете командите от раздела „Getting started“, отворете http://127.0.0.1:8800/ и въведете ключовете си в **🔑 API ключове** или свържете локален модел.

Основната програма е под лиценз [GNU AGPL-3.0](LICENSE), с [допълнителното разрешение в LICENSE-EXCEPTION.md](LICENSE-EXCEPTION.md) за зареждане на отделния модул VISION AIgent Pro.

© 2026 Сашо Ламбрев Николов — VISION AIgent

В **Настройки → Вашето име** можете по желание да въведете името си. Ако полето е празно, Вижън се обръща към вас неутрално.
