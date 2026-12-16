# EvacSim 0.1.2

[![Скачать последнюю версию EvacSim](docs/download.svg)](https://github.com/zayac-creator/EvacSim/releases/latest/download/EvacSim.zip)

[Инструкция по установке и первому запуску](#запуск-в-blender) · [Скачать EvacSim 0.1.2](https://github.com/zayac-creator/EvacSim/raw/refs/heads/main/evacsim-0.1.2.zip) · [Все релизы](https://github.com/zayac-creator/EvacSim/releases)

[EvacSim на GitHub](https://github.com/zayac-creator/EvacSim) · [Датасеты](data/) · [Обученные модели](models/) · [Автор](https://github.com/zayac-creator)

Учебный симулятор эвакуации для Blender. В трёхэтажном офисе можно проследить движение людей, сравнить маршруты и увидеть, как в модели меняется распространение дыма при разных условиях ветра. В комплект входит отдельный редактор планов для Windows.

**Быстрый просмотр без установки.** Скачайте проект и откройте [Glass.html](Versions/EvacPlan-Glass/Glass.html) в браузере. Для сравнения двух планировок откройте [Compare.html](Versions/EvacPlan-Audit/Compare.html). Оба файла содержат готовые результаты.

## Выбор дополнительного выхода

В версии 0.1.2 можно сравнить три модели на одном здании. Откройте **N → EvacSim → Новые выходы · ИИ**, выберите Ridge, k-NN или CatBoost в поле **«Модель выходов»** и нажмите **«ИИ-анализ здания»**. После смены модели повторите анализ. В автоматическом режиме используется CatBoost.

- [Обученные модели](https://github.com/zayac-creator/EvacSim/tree/main/models/exits)
- [График сравнения моделей](https://github.com/zayac-creator/EvacSim/blob/main/models/exits.png)
- [Датасет](https://github.com/zayac-creator/EvacSim/tree/main/data/exit-cv)
- [Код обучения](https://github.com/zayac-creator/EvacSim/blob/main/experiments/train_exits.py)

## Функционал версии 0.1.2

| Задача | Что можно сделать |
| --- | --- |
| Подготовить здание | Разметить этажи, стены, двери, окна и лестницы в Blender. Загрузить геометрию IFC через IfcOpenShell или поддерживаемые линии DXF. |
| Задать участников | Расставить людей и группы, настроить скорость, задержку старта и реакцию на дым. Смоделировать помощь другим участникам. |
| Сравнить пути эвакуации | Задать ширину и блокировку выходов, проложить пути через лестницы и улицу до места сбора. Посмотреть очереди и время прибытия. |
| Изменить сценарий пожара | Задать очаги, включить слоистый дым, ветер, разрушение стёкол при нагреве и перенос огня между этажами через окна. |
| Проверить оборудование | Сравнить доступность огнетушителей и пожарных кранов, охват спринклеров и время их срабатывания. Задать начало движения после сигнала датчика дыма. |
| Провести аудит | Ранжировать варианты выходов, получить предложения по размещению оборудования, применить изменения к копии сцены и сравнить два прогона. |
| Использовать данные FDS | Экспортировать расчётный сценарий и загрузить временные ряды показаний датчиков из CSV. |
| Показать результаты | Воспроизвести движение в 3D, поставить симуляцию на паузу, перемотать время, сохранить интерактивный HTML, графики, PDF или видео. |

### Пример сравнения планировок

В [демонстрационном аудите](Versions/EvacPlan-Audit/README.md) в копии офиса добавили выход и расширили проход. В обоих вариантах до места сбора добрались **11 из 13 человек**. Среднее время среди дошедших изменилось с 55,86 до 55,70 секунды. Поэтому при сравнении стоит смотреть и на время, и на тех, кто остался в здании.

## Запуск в Blender

1. Скачайте [архив расширения](https://github.com/zayac-creator/EvacSim/releases/latest/download/EvacSim.zip) и оставьте этот архив запакованным.
2. В Blender откройте **Edit → Preferences → Add-ons → меню → Install from Disk**, выберите архив и включите EvacSim.
3. Откройте [Office-Glass.blend](https://github.com/zayac-creator/EvacSim/releases/latest/download/Office-Glass.blend). В окне 3D нажмите **N → EvacSim → Запустить эвакуацию**.
4. Сравните сцены «01 · Штиль» и «02 · Боковой ветер». В [описании примера](Versions/EvacPlan-Glass/README.md) указаны ракурс, контрольные моменты и ограничения модели.

В манифесте указана минимальная версия Blender 4.2. Для готовых сцен рекомендуется Blender 5.3. В названиях файлов и внутреннем идентификаторе расширения сохранено имя EvacPlan для совместимости. Номера версий в архивных описаниях относятся к исходным экспериментам.

## Примеры и материалы

| Задача | Файлы |
| --- | --- |
| Сравнить изменения в здании | [Аудит офиса](Versions/EvacPlan-Audit/README.md) и [отчёты PDF](Versions/EvacPlan-Reports/) |
| Изучить движение людей | [Маршруты](Versions/EvacPlan-Theta/README.md), [реакция на дым](Versions/EvacPlan-Smoke/README.md), [помощь участникам](Versions/EvacPlan-Rescue/README.md) |
| Изменить условия снаружи | [Улица](Versions/EvacPlan-Street/README.md), [ветер](Versions/EvacPlan-Wind/README.md), [фасад](Versions/EvacPlan-Facade/README.md) |
| Посмотреть входные данные | [Демонстрация FDS](Versions/EvacPlan-FDS-demo/), [пример офиса](Versions/EvacPlan-Auto-Office/README.md) |
| Воспроизвести эксперименты | [Методика](docs/development.md), [модели](blender_extension/MODELS.md), [данные](data/README.md) |

## Разработка

Команды выполняются из корня проекта. Исходники расширения находятся в [blender_extension](blender_extension/). Для проверки сцены через Blender из PATH выполните

```sh
blender -b --factory-startup --disable-autoexec Versions/EvacPlan-Glass/Office-Glass.blend --python-exit-code 1 --python experiments/check_glass.py
```

При успешной проверке в журнале появится `GLASS OK`. Для сборки изменённого расширения упакуйте содержимое папки `blender_extension` без кэшей в ZIP. Файлы `blender_manifest.toml` и `__init__.py` должны лежать в корне архива.

Для отдельного редактора планов нужны Windows и .NET 8 SDK.

```powershell
dotnet build EvacPlan.csproj
dotnet run --project EvacPlan.csproj
```

Для эксперимента с размещением оборудования используйте Python 3.13 в виртуальном окружении.

```sh
python -m pip install -r requirements.txt
python experiments/train_equipment_cv.py
python experiments/train_exits.py
python models/sync.py
python models/compare.py
```

Для просмотра готовых сцен обучение не требуется. Дополнительные функции импорта IFC, расчёта FDS и экспорта PDF или видео зависят от внешних программ и библиотек Windows.

## Ограничения и лицензия

Результаты иллюстрируют поведение упрощённой модели. Их нельзя использовать для подтверждения безопасности здания или соответствия нормативам.

Код распространяется по [GNU GPL 3.0 или более поздней версии](LICENSE.md). Авторы, источники и условия использования сторонних наборов приведены в [карточке данных](data/README.md).
