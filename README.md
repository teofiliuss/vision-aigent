<img src="static/vision-aigent-192.png" alt="VISION AIgent" width="96" height="96">

# VISION AIgent / ВИЖЪН AIGENT

© 2026 Сашо Ламбрев Николов — VISION AIgent

---

## Български

**VISION AIgent** е лек личен ИИ чат, който работи на Вашия собствен компютър в браузъра. Свързва се с облачни модели (DeepSeek, Google Gemini, xAI Grok и други съвместими услуги), а по желание и с локални модели.

### Възможности
- Отговори дума по дума, бутон „Стоп“, търсене в интернет, изображения
- Панел **🔑 API ключове** за няколко доставчика
- Памет, умения (с одобрение), обобщения на разговорите, режими на контекста
- Плъгини (MCP): YouTube, Браузър, GitHub
- Глас: четене на отговорите (само при натискане на 🔊), диктовка, режим „Разговор“, Telegram
- **Инкогнито разговори** — чист чат без памет и без инструкции
- Език на интерфейса: **БГ | EN | RU**
- Полупрозрачно кристално лице на Вижън зад текста (оригинален дизайн)

### Free и Pro

| | Free (безплатно) | Pro (еднократно 9,70 $) |
|---|---|---|
| Всички функции на чата | ✔ | ✔ |
| Кристално лице зад текста | ✔ неподвижно | ✔ |
| Дишане на лицето, премигване, поглед след мишката | — | ✔ |
| Устни в синхрон с гласа | — | ✔ |
| Светещ златен камък и невронни нишки по лицето | — | ✔ |
| Живи нишки по целия прозорец | — | ✔ |
| Бъдещи Pro подобрения, автоматично | — | ✔ |
| Лиценз | GNU AGPL-3.0 | собствен лиценз (EULA) |

Pro се включва с **Pro ключ** в Настройки → „Pro ключ“ → „Активирай“. Без интернет Pro продължава да работи до 14 дни след последната успешна проверка. Ключът се пази само на Вашия компютър.

[Купи VISION AIgent Pro — 9,70 $](https://buy.polar.sh/polar_cl_YAaMU7pdYhQojApQJ8LDRA8qdigfXgrHWsFeb00nGv1). VISION AIgent Pro се продава чрез [Polar](https://polar.sh/), който е официалният продавач (merchant of record) и обработва плащанията и ДДС. Всеки ключ позволява до 3 активни компютъра; освободете място с „Деактивирай“. Купувачът намира ключа си в клиентския портал на Polar. Поддръжка: [support@tomorrowdynamics.com](mailto:support@tomorrowdynamics.com).

### Инсталиране
Нужен е **Python 3.10+**.
```bash
git clone https://github.com/teofiliuss/vision-aigent.git
cd vision-aigent
pip install -r requirements.txt
cp config.example.json config.json
cp agent-config.example.json agent-config.json
python start_chat.py
```
После отворете http://127.0.0.1:8800/ и въведете ключовете си в **🔑 API ключове**.

### Обновления
Програмата проверява изданията в GitHub и показва известие, когато има нова версия. Обновяването става само при натискане на „Обнови сега“; преди това се прави резервно копие, а разговорите, паметта и настройките не се пипат.

### Авторство и име
„VISION AIgent“ е създаден за първи път на **23 декември 2026 г.**.
„VISION AIgent“ (на български „ВИЖЪН AIGENT“) е името на продукта на Сашо Ламбрев Николов. Лицето на Вижън е оригинален дизайн.

Лиценз: [GNU AGPL-3.0](LICENSE), с [допълнително разрешение](LICENSE-EXCEPTION.md) за зареждане на модула VISION AIgent Pro. Компоненти на трети страни: [NOTICE](NOTICE).

---

## English

**VISION AIgent** is a lightweight personal AI chat that runs on your own computer in the browser. It connects to cloud models (DeepSeek, Google Gemini, xAI Grok and other compatible services) and optionally to local models.

### Features
- Token-by-token streaming, Stop button, web search, image input
- **🔑 API keys** panel for several providers
- Memory, skills (with approval), conversation summaries, context modes
- Plugins (MCP): YouTube, Browser, GitHub
- Voice: read answers aloud (only when you press 🔊), dictation, conversation mode, Telegram
- **Incognito chats** — plain chat without memory or instructions
- Interface language: **BG | EN | RU**
- Semi-transparent crystal Vision face behind the text (original design)

### Free and Pro

| | Free | Pro (one-time 9.70 $) |
|---|---|---|
| All chat features | ✔ | ✔ |
| Crystal face behind the text | ✔ still | ✔ |
| Breathing, blinking, gaze following the mouse | — | ✔ |
| Lips in sync with the voice | — | ✔ |
| Glowing golden stone and neural lines on the face | — | ✔ |
| Living filaments across the whole window | — | ✔ |
| Future Pro improvements, delivered automatically | — | ✔ |
| License | GNU AGPL-3.0 | proprietary (EULA) |

Pro is enabled with a **Pro key**: Settings → "Pro key" → "Activate". Without internet, Pro keeps working for up to 14 days after the last successful check. The key is stored only on your computer.

[Buy VISION AIgent Pro — $9.70](https://buy.polar.sh/polar_cl_YAaMU7pdYhQojApQJ8LDRA8qdigfXgrHWsFeb00nGv1). VISION AIgent Pro is sold through [Polar](https://polar.sh/), the merchant of record, which handles payments and VAT. Each key allows up to 3 active computers; free a slot with "Deactivate". Buyers find their key in the Polar customer portal. Support: [support@tomorrowdynamics.com](mailto:support@tomorrowdynamics.com).

### Installation
Requires **Python 3.10+**.
```bash
git clone https://github.com/teofiliuss/vision-aigent.git
cd vision-aigent
pip install -r requirements.txt
cp config.example.json config.json
cp agent-config.example.json agent-config.json
python start_chat.py
```
Then open http://127.0.0.1:8800/ and enter your keys in **🔑 API keys**.

### Your name

Open **Settings** and enter **Your name** if you want Vision to address you by name. This is optional and empty by default; when empty, Vision addresses you neutrally. You can also set "user_name" in config.json; a value saved in Settings takes priority. The name is stored only on your computer and is not included in incognito prompts. The header shows your configured computer name or this computer's hostname.

### Updates
The app checks GitHub Releases and shows a notice when a new version exists. It updates only when you press "Update now"; a backup is made first, and chats, memory and settings are not touched.

### Authorship and name
VISION AIgent was first created on **23 December 2026**.
"VISION AIgent" (Bulgarian: "ВИЖЪН AIGENT") is the product name of Sasho Lambrev Nikolov. The Vision face is an original design.

License: [GNU AGPL-3.0](LICENSE), with an [additional permission](LICENSE-EXCEPTION.md) for loading the VISION AIgent Pro module. Third-party components: [NOTICE](NOTICE).

---

## Русский
Интерфейс переключается на русский кнопкой **RU**. Установка — как описано выше.

## Разпространявана версия

Тази версия не включва edge-tts и търсенето ddgs. Четенето на глас е през ElevenLabs с ваш ключ или през гласа на браузъра. YouTube плъгинът е изключен по подразбиране; включете го само ако искате, и имайте предвид условията на YouTube.

Анимираното лице е включено през първите 3 дни (72 часа) от първото пускане. След това лицето остава неподвижно, докато не се активира VISION AIgent Pro. Пробният период ползва същия Pro модул, който трябва да е в папка `pro/` или да може да се изтегли.

## Distributed edition

This edition does not include edge-tts or ddgs search. Speech uses ElevenLabs with your own key, or the browser voice. The YouTube plugin is off by default and is optional.

The animated face is available for 3 days (72 hours) from the first launch. After that the face stays still until VISION AIgent Pro is activated. The trial uses the same Pro module, which must be present in `pro/` or downloadable.

В **Настройки → Вашето име** можете по желание да въведете името си. Ако полето е празно, Вижън се обръща към вас неутрално.

## TURBO (VISION AIgent Pro)

TURBO е част от VISION AIgent Pro и работи при активен Pro ключ или през 72-часовия (3-дневен) пробен период. Изданието за изтегляне включва модула Pro в папка `pro/`, така че новата инсталация получава пълния пробен период. Модулът Pro е затворен и е под LICENSE-PRO.txt; след пробния период изисква ключ.

При първото пускане на TURBO, ако липсват нужните компоненти, TURBO показва карта с въпрос за разрешение. След „Разреши“ изтегля преносим Node.js от nodejs.org (проверен с официалния SHASUMS256), двигателя DeepSeek Harness `@deepseek-ai/dsh 0.4.0-rc.2` и `playwright-core` само в папката `turbo-data/` на приложението. Не са нужни администраторски права и системният PATH не се променя. Браузърът на TURBO използва Microsoft Edge. Напредъкът се вижда в панела на TURBO; при грешка има бутон „Опитай отново“. Windows, macOS и Linux се поддържат; на macOS и Linux трябва да е инсталиран Microsoft Edge.

## TURBO (VISION AIgent Pro)

TURBO is part of VISION AIgent Pro and works with an active Pro key or during the 3-day (72-hour) trial. The download includes the Pro module in the `pro/` folder, so a new installation gets the full trial. The Pro module is closed source under LICENSE-PRO.txt and requires a key after the trial.

On the first TURBO run, if required components are missing, TURBO shows a permission card. After "Allow" it downloads a portable Node.js from nodejs.org (verified with the official SHASUMS256), the DeepSeek Harness engine `@deepseek-ai/dsh 0.4.0-rc.2` and `playwright-core`, only into the app's `turbo-data/` folder. No administrator rights are needed and the system PATH is not changed. The TURBO browser uses Microsoft Edge. Progress is shown in the TURBO panel; if setup fails, a "Try again" button is shown. Windows, macOS and Linux are supported; on macOS and Linux Microsoft Edge must be installed.
