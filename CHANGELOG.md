# Changelog — VISION AIgent / ВИЖЪН AIGENT

© 2026 Сашо Ламбрев Николов — VISION AIgent

## 1.4.2 — 02.01.2027
- Пълният пробен период на VISION AIgent Pro вече е 3 дни (72 часа) от първото пускане вместо 24 часа. Вече започнатите пробни периоди също се удължават до 72 часа от първоначалното начало, включително ако предишните 24 часа са изтекли, но не са минали 72 часа. Началото на пробния период не се нулира.
- The full VISION AIgent Pro trial now lasts 3 days (72 hours) from the first launch, instead of 24 hours. Trials that have already started are also extended to 72 hours from their original start, including trials whose previous 24 hours expired but which started less than 72 hours ago. The trial start is not reset.

## 1.4.1 — 01.01.2027
- Изданието за изтегляне включва модула VISION AIgent Pro 1.4.1, така че нова инсталация получава пълния 24-часов пробен период: живо лице, TURBO, автоматичен избор на режим, дълбоко мислене и правила за поведение. Модулът Pro остава затворен (pro/LICENSE-PRO.txt) и след пробния период изисква ключ.
- Обновяването на основната програма добавя включения модул Pro само ако липсва или е по-стар; по-нов модул от сървъра за Pro обновления не се заменя.
- The download includes the VISION AIgent Pro 1.4.1 module, so a new installation gets the full 24-hour trial: live face, TURBO, automatic mode selection, deep thinking and behavior rules. The Pro module stays closed source (pro/LICENSE-PRO.txt) and requires a key after the trial.
- A core update adds the bundled Pro module only if it is missing or older; a newer module from the Pro update server is not replaced.
- При първото пускане на TURBO, ако липсват компоненти, се показва една карта за разрешение (Разреши / Откажи). След разрешение се изтеглят преносим Node.js от nodejs.org (проверен с SHASUMS256), @deepseek-ai/dsh 0.4.0-rc.2 и playwright-core само в turbo-data/, без администраторски права и без промяна на PATH. Напредъкът е в панела на TURBO; при грешка има „Опитай отново“. Ако Microsoft Edge липсва, се показва съобщение.
- On the first TURBO run, if components are missing, one permission card is shown (Allow / Deny). After approval, a portable Node.js from nodejs.org (verified with SHASUMS256), @deepseek-ai/dsh 0.4.0-rc.2 and playwright-core are downloaded only into turbo-data/, without administrator rights and without changing PATH. Progress is shown in the TURBO panel; if setup fails there is "Try again". If Microsoft Edge is missing, a message is shown.

## 1.4.0 — 01.01.2027
- Поддръжка на Pro функциите от VISION AIgent Pro 1.4.0: модулът Pro вече може да носи и сървърни функции, които се включват само при активен Pro лиценз или през 24-часовия пробен период. След края на пробния период те се изключват, а записаните данни се запазват.
- Гласов разговор: фразата „момент да помисля“ се казва само ако отговорът не е започнал до 3 секунди; след нея отговорът се изговаря в същата опашка.
- Support for the VISION AIgent Pro 1.4.0 features: the Pro module can now carry server-side features, enabled only with an active Pro license or during the 24-hour trial. After the trial ends they lock, and saved data is kept.
- Voice conversation: the "let me think" filler is spoken only if the answer has not started within 3 seconds; the answer is then spoken in the same queue.

## 1.3.1 — 01.01.2027
- Вградени настройки за покупка и активиране на VISION AIgent Pro чрез Polar; автоматични Pro обновления от сървъра за обновления.
- Built-in settings for purchasing and activating VISION AIgent Pro through Polar; automatic Pro updates from the update server.

## 1.3.0 — 31.12.2026
- VISION AIgent Pro се купува и активира чрез Polar, който е официалният продавач (merchant of record): до 3 активации на ключ и ясни съобщения при грешки в лиценза.
- VISION AIgent Pro is purchased and activated through Polar, the merchant of record: up to 3 activations per key and clear license error messages.

## 1.2.3 — 31.12.2026
- Четене на глас: гласът пропуска Markdown форматирането, кавичките, емоджитата и декоративните символи. Текстът на екрана остава непроменен.
- Text-to-speech: spoken replies omit Markdown formatting, quotation marks, emoji, and decorative symbols. Displayed text remains unchanged.

## 1.2.2 — 31.12.2026
- Лично за всеки потребител: премахнати са останалите имена на създателя и неговите компютри от интерфейса и описанията. Добавена е незадължителна настройка „Вашето име“; заглавието показва текущия компютър.
- Personal for every user: removed remaining creator and machine names from the interface and tool descriptions. Added an optional "Your name" setting; the header shows the current computer.

## 1.2.1 — 31.12.2026
- Поправка: кодът за обратната връзка и преводите за избор на микрофон е върнат в основния скрипт. Формата за обратна връзка отново се отваря.
- Fix: the feedback code and microphone-picker translations are back inside the main script. The feedback form opens again.

## 31.12.2026 — VISION AIgent
- Нови имена и икона: продуктът вече се казва VISION AIgent. Асистентът остава Вижън. В заглавието има малко изображение на кристалното лице.
- New name and icon: the product is now VISION AIgent. The assistant is still Vision. A small crystal face appears in the header.

## 1.2.0 — 30.12.2026
- Плъзгач на лицето 25–80%, по подразбиране 40%.
- 44 езика на интерфейса, падащ списък с родни имена, RTL за иврит, арабски, урду и персийски. Преводите са машинни.
- 24-часов пробен период на анимираното лице от първото пускане; после остава неподвижното лице, докато не се активира Pro.
- Разпространявана версия: без edge-tts и ddgs; YouTube плъгинът е изключен по подразбиране.
- Вградено личностно ядро, винаги първо в системния промпт. Инкогнито разговорите остават без системен промпт.
- Face slider 25–80% (default 40%), 44 UI languages with RTL, 24-hour animated-face trial, distributed edition without edge-tts/ddgs, built-in personality core.

## 1.1.0 — 30.12.2026
- Free / Pro: безплатната версия показва неподвижното кристално лице; анимацията (дишане, устни в синхрон с гласа, невронни нишки по лицето и по целия прозорец) е в отделния модул VISION AIgent Pro.
- Настройки: поле „Pro ключ“ с „Активирай“ / „Деактивирай“ (BG/EN/RU), бележка Pro и линк за покупка.
- Лиценз през Lemon Squeezy License API; офлайн работа до 14 дни след последната успешна проверка.
- Автоматични Pro обновления (най-много веднъж дневно), предишният Pro модул се пази като резервно копие.
- Известие за нова версия от GitHub Releases и предпазливо обновяване с резервно копие.
- Лиценз на основната програма: GNU AGPL-3.0. Добавени README (BG/EN), NOTICE, CHANGELOG.
- Free / Pro split: the free version shows the still crystal face; the animation is the separate VISION AIgent Pro module.
- Settings: "Pro key" field with Activate / Deactivate, license via Lemon Squeezy, 14-day offline grace.
- Update notice from GitHub Releases; core licensed under GNU AGPL-3.0.

## 30.12.2026 — Animated crystal face + neural filaments
## 25.12.2026 — Incognito chats
## 25.12.2026 — Voice: no automatic reading; smaller conversation button; taller input
## 24.12.2026 — Assistant identity is Vision; context modes and voice; MCP plugins; summaries; Telegram; skills; memory RAG
## 23.12.2026 — Initial release with BG/EN/RU language switcher (first created 23 Dec 2026)
