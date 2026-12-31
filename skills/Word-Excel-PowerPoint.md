# Word Excel PowerPoint
Описание: Работа с офис документи Word, Excel и PowerPoint: word, docx, excel, xlsx, таблица, powerpoint, pptx, презентация, електронна таблица, офис документ.

## Стъпки
1. Намери файла с `search_files` (*.docx, *.xlsx, *.pptx).
2. Тези файлове са ZIP архиви с XML. За да прочетеш текста, можеш с одобрение да ползваш `run_command` в PowerShell върху копие на файла: Word — word/document.xml; Excel — xl/sharedStrings.xml и листовете; PowerPoint — ppt/slides/slideN.xml. Никога не променяй оригинала.
3. За таблици предложи износ в CSV, ако потребителят иска обработка.
4. За нов документ предложи формат, който се отваря навсякъде (напр. HTML, който Word отваря, или CSV за Excel), или дай готово съдържание за поставяне.
5. Запиши резултата с `write_file` (иска одобрение) с ново име.
