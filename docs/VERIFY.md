# Проверка Windows-клиента 0.5.4

Версия для Windows 10 и 11 x64. Команды ниже выполняются в PowerShell из корня репозитория. Для проверки достаточно Python 3.12. Сборка программы и тесты хранилища требуют Windows. Можно сначала ознакомиться с кодом без запуска.

## 1. Сверить скачанный файл

Сохраните файлы релиза в отдельную папку. В примерах используется стандартная папка загрузок. Если у вас другой путь, измените переменную `$downloads`.

```powershell
$downloads = Join-Path $HOME 'Downloads'
Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $downloads 'neirocomm.exe')
Get-Content -LiteralPath .\version\SHA256SUMS.txt
```

Сравните полученную строку SHA-256 со строкой для `neirocomm.exe`. Для дополнительной сверки доступны [контрольные суммы на сайте neirocomm](https://app.neirocomm.ru/assets/windows/0.5.4/SHA256SUMS.txt) и [архив исходников 0.5.4](https://app.neirocomm.ru/assets/windows/0.5.4/source.zip). Сетевой установщик скачивает текущую версию с GitHub. После обновления приложения возьмите контрольные суммы именно установленной версии.

Установщик и приложение 0.5.4 выпускаются без подписи издателя Windows Authenticode. При несовпадении хеша откажитесь от запуска. Не отключайте средства защиты Windows.

## 2. Сравнить код с архивом

Возьмите файл `source.zip` из релиза или по ссылке выше. Автоматически сформированный GitHub архив «Source code (zip)» содержит весь репозиторий, поэтому его хеш отличается от хеша файла `source.zip`.

```powershell
py -3.12 -I .\tools\verify.py
py -3.12 -I .\tools\verify.py --source (Join-Path $downloads 'source.zip') --app (Join-Path $downloads 'neirocomm.exe')
```

[Скрипт проверки](../tools/verify.py) использует стандартную библиотеку Python. Он читает локальные файлы, проверяет 79 контрольных сумм из [client.sha256](../version/client.sha256) и при наличии `--source` сравнивает каждый файл архива с каталогом [client](../client/). Файлы, добавленные локально вне списка, в проверку не входят. Для сборки берите чистую копию репозитория.

Установленное приложение можно проверить отдельно, если у вас версия 0.5.4.

```powershell
$app = Join-Path $env:LOCALAPPDATA 'neirocomm\app\versions\0.5.4\neirocomm.exe'
py -3.12 -I .\tools\verify.py --app $app
```

Строка SHA-256 подтверждает совпадение файла с выбранным образцом. Хеш готового EXE не устанавливает, из каких исходников он был собран. Проверяйте и происхождение самих контрольных сумм.

<a id="tests"></a>

## 3. Проверить обращения к серверу

Для независимого просмотра логики начните с [разбора потока данных](LOCAL-DATA.md) и [тестов](../client/test_client.py). Проверки используют тестовый транспорт и подставные значения. Для них не нужны ваши аккаунты, действующие ключи или переписка.

```powershell
Set-Location .\client
py -3.12 -m venv .venv
$python = (Resolve-Path .\.venv\Scripts\python.exe).Path
& $python -m pip install -r requirements.txt
& $python -m unittest discover -v
```

Изучите результаты `test_private_values_blocked_before_https`, `test_two_factor_stays_local`, `test_no_redirect` и `test_pending_session_is_not_shared_across_profile_switch`. Тесты `test_startup_is_local_typed_and_reversible` и `test_startup_and_manual_window_activation` проверяют автозапуск и ручное открытие окна без записи в реестр. Эти тесты относятся к клиенту neirocomm. Логику самого Telegram и внешних программ Codex и Claude Code они не проверяют.

Встроенный интерфейс поставляется собранным. Распаковать HTML, JavaScript и стили для просмотра можно из каталога `client`.

```powershell
$ui = Join-Path $env:TEMP ("neirocomm-ui-" + [guid]::NewGuid())
Expand-Archive -LiteralPath .\ui.zip -DestinationPath $ui
Get-ChildItem -LiteralPath $ui
```

## 4. Пересобрать установщик

Оставаясь в каталоге `client`, выполните команды ниже. Используется та же переменная `$python`, что и на предыдущем шаге. Требуется .NET Framework 4.8. Скрипт скачивает закреплённую версию компилятора из NuGet и проверяет контрольную сумму. Для сборки установщика реквизиты Telegram не нужны.

```powershell
& $python .\installer\build.py
Get-FileHash .\release\neirocommSetup.exe -Algorithm SHA256
& $python -I ..\tools\verify.py --installer .\release\neirocommSetup.exe
```

При проверке версии 0.5.4 установщик, собранный из этого набора файлов на машине выпуска, побайтно совпал с опубликованным. Отдельную подпись [описания версии приложения](../version/release.txt) проверяет [код установщика](../client/installer/Release.cs) с помощью [открытого ключа](../client/installer/trust.xml). Внутренняя подпись обновлений и Authenticode выполняют разные задачи.

## 5. Пересобрать полный EXE

В каталоге `client` выполните команды в окружении из раздела 3. Для сборки использовались CPython 3.12.14 x64, закреплённые зависимости и пакеты NuGet из скрипта сборки.

```powershell
& $python .\build.py
Get-FileHash .\release\neirocomm.exe -Algorithm SHA256
& $python -I ..\tools\verify.py --app .\release\neirocomm.exe
```

Совпадение SHA-256 подтверждает побайтовую идентичность пересобранного файла выпуску. В другом окружении результат может отличаться. Проверьте версии инструментов и зависимости. Не запускайте файл с необъяснёнными отличиями. Для отдельной сборки с собственными реквизитами Telegram есть [личный режим](../client/README.md).

## 6. Проверить источник обновлений

[Updates.cs](../client/installer/Updates.cs) отправляет ключ установки только в API neirocomm. [Release.cs](../client/installer/Release.cs) проверяет подпись описания версии встроенным открытым ключом. Адрес EXE формируется по номеру версии. Запрос к GitHub и переход на его файловый сервер выполняются без авторизации. Программа активирует файл после сверки SHA-256 и автономного теста. При запуске полного EXE из папки загрузок этот же механизм проверяет локальный файл.
