# Стандарт кодировок и совместимости

**Версия:** 1.0 · **Дата:** 2026-12-06
**Основание:** ADR-016
**Статус:** обязателен для всех новых файлов, релизов и артефактов проекта

## 1. Зачем

Единая кодировка нужна не для красоты, а чтобы система не ломалась на границах: Windows-хост → Docker → PostgreSQL → Python → JSON → ZIP → PowerShell. Каждая такая граница имеет свою однобайтовую кодировку по умолчанию, и русский текст на ней превращается в мусор. Одна из поломок уже случилась: имена файлов отчётов в архиве релизов были записаны в Windows-1251 и сохранены в ZIP **без UTF-8-флага**, поэтому при чтении однобайтовые байты интерпретировались как CP437 и превращались в символы вроде `╨₧╤é╤ç╨╡╤é`.

## 2. Нормативные требования

| Среда | Требование | Как обеспечивается |
|---|---|---|
| Исходный код Python | UTF-8 без BOM | PEP 3120, проверка скриптом |
| SQL-миграции | UTF-8 без BOM | То же |
| Документация, отчёты, .txt | UTF-8 без BOM | То же |
| Перевод строки в репозитории | LF для .py, .sql, .md, .yaml, .txt; CRLF для .ps1, .bat, .cmd | .gitattributes |
| Имена файлов | Только UTF-8; кириллица допустима; Windows-1251 недопустима | Проверка скриптом |
| ZIP-архивы | Имена с UTF-8-флагом (бит 0x800) | Сборка через zipfile или 7z с опцией включения UTF-8 |
| PostgreSQL | Кластер в UTF-8 | POSTGRES_INITDB_ARGS с --encoding=UTF8 |
| Docker-образы | LANG=C.UTF-8, LC_ALL=C.UTF-8, PYTHONUTF8=1, PYTHONIOENCODING=utf-8 | ENV в Dockerfile и Dockerfile.mock |
| JSON | UTF-8, ensure_ascii=False, запись с явной кодировкой | Код приложения |
| Логи и вывод | UTF-8 в stdout и stderr | PYTHONIOENCODING=utf-8 |
| Git | core.quotepath false, .gitattributes | Настройка репозитория |
| Windows-хост | chcp 65001, UTF-8 для PowerShell и Python | Инструкция ниже |

## 3. Python

- Исходные файлы сохраняются в UTF-8 **без BOM**. Python 3 читает исходники как UTF-8 по умолчанию (PEP 3120); BOM не требуется и нежелателен.
- Любая работа с файлами — только через явную кодировку:

```python
with open(path, 'r', encoding='utf-8') as fh:
    ...
```

- JSON сохраняется так:

```python
with open(path, 'w', encoding='utf-8') as fh:
    json.dump(data, fh, ensure_ascii=False, indent=2)
```

- print() и логирование — в UTF-8: PYTHONUTF8=1 и PYTHONIOENCODING=utf-8 выставлены в образе.
- Никогда не «лечи» текст перекодировкой на лету. Перекодировка допустима один раз — при разборе старых артефактов; в рабочем коде она маскирует источник проблемы.

## 4. PostgreSQL

- Кластер создаётся в UTF-8: в compose.yaml задан POSTGRES_INITDB_ARGS с --encoding=UTF8. Локаль не меняется — она влияет на порядок сортировки, а не на кодировку.
- Проверка фактического состояния:

```sql
SHOW server_encoding;   -- ожидается UTF8
SHOW client_encoding;   -- ожидается UTF8
```

- Клиент psycopg работает в UTF-8 по умолчанию; параметр client_encoding не переопределяется.
- Локаль БД и локаль хоста независимы: данные в UTF-8 хранятся одинаково при любой локали сервера.

## 5. Docker и Compose

В Dockerfile и Dockerfile.mock зафиксировано:

```dockerfile
ENV LANG=C.UTF-8 LC_ALL=C.UTF-8 \
    PYTHONUTF8=1 PYTHONIOENCODING=utf-8
```

Зачем: без LANG образ наследует локаль POSIX, и Python может печатать кириллицу в stdout по-разному в зависимости от локали хоста, из которого запущен docker compose. PYTHONUTF8=1 включает режим UTF-8 принудительно, PYTHONIOENCODING=utf-8 фиксирует кодировку потоков вывода.

## 6. Windows-хост и PowerShell

Это место, где ломается больше всего.

```powershell
chcp 65001                       # кодировка консоли UTF-8
$env:PYTHONUTF8 = '1'           # Python читает и пишет файлы как UTF-8
$env:PYTHONIOENCODING = 'utf-8' # stdout и stderr в UTF-8
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
```

**PowerShell 5.1 против PowerShell 7:**

| | PowerShell 5.1 | PowerShell 7+ |
|---|---|---|
| Чтение .ps1 с кириллицей | файл должен быть UTF-8 **с BOM**, иначе читается как ANSI | UTF-8 по умолчанию, BOM не нужен |
| $OutputEncoding | по умолчанию ASCII — ломает передачу кириллицы в нативные команды | UTF-8 |
| Out-File -Encoding | utf8 даёт BOM | utf8NoBOM |

**Сохранение вывода команд в лог:**

```powershell
docker compose --profile test run --rm itprovision-tests 2>&1 |
    Tee-Object -FilePath run.log -Encoding utf8
```

Если лог нужен для разбора дефекта — сохраняйте его так, а не перенаправляем через одиночный угол: перенаправление в PowerShell 5.1 пишет в кодировке консоли по умолчанию.

**Готовый скрипт run_tests.ps1** вызывает только docker и не пишет кириллицу в файлы, поэтому не зависит от кодировки хоста. Если скрипт дополнить выводом в лог — сохраняйте его в UTF-8 **с BOM** для совместимости с PowerShell 5.1.

## 7. Архивы ZIP

ZIP хранит имена без кодировки, но имеет флаг 0x800 — «имя записано в UTF-8». Если флаг не выставлен, однобайтовые байты читаются как CP437, и русские имена превращаются в мусор.

| Способ | Результат |
|---|---|
| zipfile.ZipFile (Python) | флаг 0x800 выставляется автоматически |
| 7z с опцией включения UTF-8 для имён | однобайтовые имена кодируются как UTF-8 |
| zip (Info-ZIP) без опций | **зависит от локали**, флаг может не выставиться |
| Проводник Windows, 7-Zip | обычно ставят флаг, но не для всех имён |

**Правило проекта:** релизные архивы собираются только через zipfile с UTF-8-флагом. Проверка — в tools_check_encoding.py.

## 8. Git

```bash
git config core.quotepath false     # показывать кириллицу в выводе git, а не \uXXXX
```

Файл .gitattributes в репозитории фиксирует переводы строк и кодировку:

```
* text=auto
*.py text eol=lf
*.md text eol=lf
*.ps1 text eol=crlf
*.md working-tree-encoding=UTF-8
```

## 9. Имена файлов

- Имя файла — всегда UTF-8. Кириллица в именах допустима и используется в отчётах вида ITProvision_0.6.3.5_Отчет.txt.
- Кодировка Windows-1251 в именах недопустима: она несовместима с ZIP без флага, с Git на Linux и с Docker-образами на разных хостах.
- В репозитории не должно быть файлов с BOM: BOM ломает скрипты .ps1 на PowerShell 5.1 и некоторые парсеры SQL.

## 10. Диагностика типовых симптомов

| Симптом | Причина | Лечение |
|---|---|---|
| Символы вроде ╨₧╤é в именах файлов | cp1251 записан в ZIP без UTF-8-флага | Переименовать файлы, пересобрать архив с флагом 0x800 |
| Р°СЂРёРІРµС‚ | UTF-8 прочитан как cp1251 | Открыть в редакторе с UTF-8 или перекодировать один раз |
| UnicodeDecodeError: 'utf-8' codec can't decode | файл не в UTF-8 | Перекодировать один раз в UTF-8 и проверить скриптом |
| UnicodeEncodeError: 'ascii' codec в логах | локаль контейнера не UTF-8 | Выставить LANG=C.UTF-8 и PYTHONIOENCODING=utf-8 |
| json.decoder.JSONDecodeError на файле с BOM | файл записан с BOM | Перезаписать без BOM |
| Кириллица в имени пропала в git status | включён core.quotepath | git config core.quotepath false |
| В PowerShell вместо букв — Р°СЂ | $OutputEncoding в ASCII | $OutputEncoding = [System.Text.Encoding]::UTF8 и chcp 65001 |

## 11. Проверка

```bash
python tools_check_encoding.py
```

Скрипт проверяет:

- все текстовые файлы читаются как UTF-8;
- BOM отсутствует;
- имена файлов не содержат следов cp1251 или CP437;
- в ZIP-архивах имена с не-ASCII сохранены с флагом 0x800.

Код возврата 0 — нарушений нет, 1 — нарушения найдены. Запуск выполняется перед каждым выпуском релиза; ненулевой код возврата блокирует выпуск.

## 12. Чек-лист перед выпуском релиза

- [ ] python tools_check_encoding.py завершился с кодом 0.
- [ ] Архив релиза собран с UTF-8-флагом: команда проверки archive_names_zipfile.py должна вернуть пустой список.
- [ ] Имена файлов отчётов читаются в Проводнике Windows и в ls в Linux.
- [ ] Файлы .ps1 сохранены в UTF-8 (с BOM, если используется PowerShell 5.1).
- [ ] Логи сохранены через Tee-Object -Encoding utf8.
- [ ] В compose.yaml и Dockerfile присутствуют LANG, LC_ALL, PYTHONUTF8, PYTHONIOENCODING.
- [ ] SHOW server_encoding в базе возвращает UTF8.
