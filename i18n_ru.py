"""Interfața în rusă pentru tehnicieni (opțională, aleasă din „Contul meu”).

Traducerea se face pe pagina gata randată: textele vizibile care se potrivesc exact (sau după un tipar)
se înlocuiesc. Datele introduse de oameni (observații, mesaje, nume) rămân cum au fost scrise.
Denumirile lucrărilor și ale etapelor se traduc după glosar.
"""
import html as _html
import json
import re

UI = {
    # meniu, general
    "Cazuri": "Работы", "Laborator": "Лаборатория", "Producție": "Производство", "Scanează QR": "Сканировать QR", "Modificări la cazurile mele": "Изменения в моих работах", "Modificări la cazuri": "Изменения в работах", "Deschide": "Открыть", "Am văzut toate": "Все просмотрено", "Nicio modificare nouă. ✓": "Новых изменений нет. ✓", "Modificări noi în acest caz": "Новые изменения в этой работе", "Clinica": "Клиника",
    "Stoc materiale": "Склад материалов", "Manoperele mele": "Моя оплата", "Contul meu": "Мой аккаунт", "Ieșire": "Выход",
    "Meniu": "Меню", "Închide meniul": "Закрыть меню", "Caută: pacient, doctor, nr…": "Поиск: пациент, врач, №…",
    "Caută o lucrare": "Найти работу", "Caută după cod, pacient, doctor, clinică…": "Поиск по коду, пациенту, врачу, клинике…",
    "Caută după cod, pacient, client…": "Поиск по коду, пациенту, клиенту…", "Caută": "Найти",
    "Comenzi primite": "Входящие заказы", "+ Comandă nouă": "+ Новый заказ", "Comandă nouă": "Новый заказ",
    "Comenzi": "Заказы", "Coada de producție": "Очередь производства", "Șarje": "Партии", "Clienți": "Клиенты",
    "Contacte clienți": "Контакты клиентов", "Panou": "Панель", "Setări": "Настройки", "Lucrare nouă": "Новая работа",
    "+ Lucrare nouă": "+ Новая работа", "Situația mea": "Моя сводка",
    # statusuri
    "Active": "Активные", "Nou": "Новая", "nou": "новое", "Design în lucru": "Дизайн в работе",
    "Așteaptă aprobarea doctorului": "Ждёт одобрения врача", "Corecturi cerute": "Запрошены исправления",
    "În producție": "В производстве", "Gata": "Готово", "Arhivă": "Архив", "Toate": "Все", "Doar ale mele": "Только мои",
    "Livrat": "Сдано", "Anulat": "Отменено", "Primit în laborator": "Принято в лаборатории", "Primit": "Принято",
    "Livrată": "Сдана", "Finalizată": "Завершена", "Gata de ridicat": "Готово к выдаче", "în lucru": "в работе",
    "Noi, încă neprimite": "Новые, ещё не принятые", "Dată în lucru": "Запущена в работу", "Date în lucru": "Запущены в работу",
    # tabele
    "Cod": "Код", "Pacient": "Пациент", "Pacientul": "Пациент", "Doctor / clinică": "Врач / клиника", "Lucrare": "Работа",
    "Dinți": "Зубы", "Termen": "Срок", "Status": "Статус", "Tehnician": "Техник", "Fișiere": "Файлы", "Client": "Клиент",
    "Doctor": "Врач", "Clinică": "Клиника", "Telefon": "Телефон", "Culoare": "Цвет", "Creat": "Создано",
    "Observații": "Примечания", "Data": "Дата", "Caz": "Работа", "Nr.": "№", "Cant.": "Кол.", "Cantitate": "Количество",
    "Tarif": "Тариф", "Sumă": "Сумма", "Manoperă": "Операция", "Manopere": "Операции", "Total": "Итого",
    "Pacient · clinică": "Пациент · клиника", "Email": "Email", "Varianta": "Вариант", "Variantă": "Вариант",
    "Tip": "Тип", "Notă": "Заметка", "Ora": "Время", "Preț": "Цена",
    "neatribuit": "не назначен", "Neatribuit": "Не назначен", "— neatribuit —": "— не назначен —",
    "Niciun caz găsit.": "Работы не найдены.", "Nimic aici.": "Здесь пусто.", "fără termen": "без срока",
    "URGENT": "СРОЧНО", "⚡ URGENT": "⚡ СРОЧНО", "⚡ Urgent": "⚡ Срочно", "Normal": "Обычно", "⚡ Caz urgent": "⚡ Срочная работа",
    # producție / scanare
    "Fiecare lucrare, în etapa în care se află. Scanează eticheta de pe lădiță ca s-o muți mai departe.":
        "Каждая работа на своём этапе. Отсканируйте этикетку на коробке, чтобы передвинуть её дальше.",
    "Scanează": "Сканировать", "Fișe QR pentru lucrările noi": "QR-карточки для новых работ",
    "Fișe QR pentru lucrările noi și primite": "QR-карточки для новых и принятых работ",
    "Design (CAD)": "Дизайн (CAD)", "corecturi": "исправления", "Aprobare medic": "Одобрение врача",
    "Așteaptă medicul": "Ждёт врача", "Frezare / printare": "Фрезеровка / печать", "Sinterizare": "Спекание",
    "Ceramică / finisare": "Керамика / финиш", "Control calitate": "Контроль качества", "Gata de livrare": "Готово к сдаче",
    "Scanează eticheta": "Отсканируйте этикетку", "Îndreaptă camera spre codul QR de pe lădiță.": "Наведите камеру на QR-код на коробке.",
    "Pe acest telefon, deschide camera obișnuită și îndreapt-o spre codul QR: se deschide direct lucrarea. Sau scrie codul mai jos.":
        "На этом телефоне откройте обычную камеру и наведите её на QR-код — работа откроется сразу. Или введите код ниже.",
    "Deschide": "Открыть", "Cod lucrare, ex. 1L-2026-0012": "Код работы, напр. 1L-2026-0012", "Scanează alta": "Сканировать другую",
    "Trece la:": "Перейти к:", "Deschide cazul →": "Открыть работу →", "Deschide fișa completă →": "Открыть полную карточку →",
    # cont
    "Notificări": "Уведомления",
    "Primești lucrările noi, aprobările și mesajele de la medici pentru lucrările tale.":
        "Вы получаете новые работы, одобрения и сообщения врачей по вашим работам.",
    "Pe email": "По email", "Pe Telegram": "В Telegram", "Salvează": "Сохранить",
    "Notificările pe Telegram nu sunt încă activate de laborator.": "Уведомления в Telegram ещё не включены лабораторией.",
    "Trimiterea pe email nu e încă activată de laborator.": "Отправка по email ещё не включена лабораторией.",
    "Schimbă parola": "Сменить пароль", "Parola actuală": "Текущий пароль", "Parola nouă (minim 8 caractere)": "Новый пароль (минимум 8 символов)",
    "Conectează Telegram": "Подключить Telegram", "Telegram conectat": "Telegram подключён", "Deconectează": "Отключить",
    "Primește notificările instant pe telefon: apasă butonul, iar în Telegram apasă": "Получайте уведомления на телефон: нажмите кнопку, а в Telegram нажмите",
    "Limba interfeței": "Язык интерфейса", "Română": "Română", "Русский": "Русский",
    "Parola a fost schimbată.": "Пароль изменён.", "Parola actuală este greșită.": "Текущий пароль неверный.",
    "Parola nouă trebuie să aibă minim 8 caractere.": "Новый пароль должен быть не короче 8 символов.",
    # salariu
    "⬇ PDF": "⬇ PDF", "⬇ Excel": "⬇ Excel", "Luna aceasta": "Этот месяц", "Luna trecută": "Прошлый месяц",
    "Trimestrul acesta": "Этот квартал", "Anul acesta": "Этот год", "Lună întreagă": "Весь месяц", "De la": "С", "Până la": "По",
    "Afișează": "Показать", "De plată": "К оплате", "Total de plată": "Итого к оплате", "Rezumat pe manopere": "Сводка по операциям",
    "Nicio manoperă în această perioadă.": "За этот период операций нет.", "Nicio manoperă înregistrată încă.": "Операций ещё нет.",
    # pagina cazului
    "← Cazuri": "← Работы", "⚡ Marchează urgent": "⚡ Отметить срочно", "Marchează urgent": "Отметить срочно",
    "scoate urgența": "снять срочность", "Fișă QR": "QR-карточка", "⬇ Descarcă tot (.zip)": "⬇ Скачать всё (.zip)",
    "⬇ Descarcă toate (.zip)": "⬇ Скачать все (.zip)", "Adaugă informații": "Добавить информацию",
    "Probe, poze, o scanare nouă sau ajustări: totul rămâne în acest caz, nu se deschide unul nou.":
        "Примерки, фото, новый скан или правки: всё остаётся в этой работе, новая не создаётся.",
    "Probă machetă / wax-up": "Примерка макета / wax-up", "Probă carcasă / schelet": "Примерка каркаса",
    "Probă dinți (try-in)": "Примерка зубов (try-in)", "Scanare / amprentă nouă": "Новый скан / оттиск",
    "Poze clinice": "Клинические фото", "Ajustări cerute": "Запрошенные правки", "Altele": "Другое",
    "Poze / STL / fișiere": "Фото / STL / файлы", "trage aici sau apasă": "перетащите сюда или нажмите",
    "Adaugă la caz": "Добавить в работу", "Vizualizare 3D": "3D-просмотр",
    "Rotește: click stânga · Mută: click dreapta · Zoom: rotița": "Вращение: левая кнопка · Сдвиг: правая кнопка · Масштаб: колесо",
    "Fereastră:": "Окно:", "Os": "Кость", "Țesut moale": "Мягкие ткани", "Suprafață": "Поверхность", "Se pregătește…": "Подготовка…",
    "Click: navigare între secțiuni · Rotița: schimbă felia · Click dreapta + trage (sau Shift): contrast · În 3D: trage pentru rotire":
        "Клик: переход между срезами · Колесо: сменить срез · Правая кнопка + тянуть (или Shift): контраст · В 3D: тянуть для вращения",
    "Poze": "Фото", "📷\xa0 Fă o poză la lucrare": "📷\xa0 Сфотографировать работу", "🖼 Alege din galerie (mai multe)": "🖼 Выбрать из галереи (несколько)",
    "📷 Încă o poză": "📷 Ещё фото", "🖼 Din galerie": "🖼 Из галереи", "La ce etapă sunt pozele?": "К какому этапу фото?",
    "Arată pozele și clinicii": "Показать фото и клинике", "Salvează în caz": "Сохранить в работу",
    "Clinica nu vede această poză": "Клиника не видит это фото", "Poze la această etapă": "Фото на этом этапе",
    "Descarcă": "Скачать", "Design (laborator)": "Дизайн (лаборатория)", "Scanare intraorală": "Внутриротовой скан",
    "CBCT / DICOM": "КЛКТ / DICOM", "Document / fișă": "Документ / карточка", "Poză": "Фото", "Alt fișier": "Другой файл",
    "Trage fișierele aici": "Перетащите файлы сюда", "sau apasă": "или нажмите", "sau apasă pentru a alege": "или нажмите, чтобы выбрать",
    "Încarcă": "Загрузить", "Discuție": "Обсуждение", "Trimite": "Отправить", "Înregistrează mesaj vocal": "Записать голосовое",
    "se înregistrează…": "идёт запись…", "Oprește": "Стоп", "Șterge": "Удалить", "Niciun mesaj încă.": "Сообщений пока нет.",
    "Niciun fișier încă.": "Файлов пока нет.", "Niciun fișier STL / PLY / OBJ încă.": "Файлов STL / PLY / OBJ пока нет.",
    "Niciun CBCT încă. Încarcă fișiere .dcm sau o arhivă .zip cu tipul „CBCT / DICOM”.": "КЛКТ пока нет. Загрузите файлы .dcm или архив .zip с типом «КЛКТ / DICOM».",
    "Scrie un mesaj pentru doctor… sau înregistrează unul vocal": "Напишите сообщение врачу… или запишите голосовое",
    "Mesaj vocal": "Голосовое сообщение", "STL, PLY, OBJ, poze, CBCT (.zip), PDF": "STL, PLY, OBJ, фото, КЛКТ (.zip), PDF",
    "Tip fișiere": "Тип файлов", "Fișiere prin link": "Файлы по ссылке", "🔗 link": "🔗 ссылка",
    "⬇ Importă toate în caz": "⬇ Импортировать все в работу", "✓ importat în caz": "✓ импортировано в работу",
    "„Importă” descarcă fișierele direct în caz, dacă linkul e public („oricine are linkul”).":
        "«Импорт» скачивает файлы прямо в работу, если ссылка публичная («всем, у кого есть ссылка»).",
    "sau copiază din folder și lipește cu Ctrl+V": "или скопируйте из папки и вставьте Ctrl+V",
    # etape
    "Etape de lucru": "Этапы работы", "📦 Fișiere pentru producție": "📦 Файлы для производства", "Preluat": "Взял",
    "Predat": "Сдал", "aici e lucrarea": "работа здесь", "așteaptă preluarea": "ждёт, кто возьмёт", "⏭ Sari peste": "⏭ Пропустить",
    "Preiau": "Беру", "Predau": "Сдаю", "Predau mai departe": "Сдаю дальше", "Preiau lucrarea": "Беру работу",
    "Etapa nu e necesară pe acest caz": "Этап не нужен в этой работе", "Totuși o fac: preiau etapa": "Всё же делаю: беру этап",
    "Totuși am făcut-o: predau": "Всё же сделал: сдаю", "Încarcă întâi fișierele de producție": "Сначала загрузите файлы для производства",
    "⚠ Încarcă fișierele de producție (STL / constructionInfo) ca să poți preda etapa →":
        "⚠ Загрузите файлы для производства (STL / constructionInfo), чтобы сдать этап →",
    "+ Lucrare suplimentară": "+ Дополнительная работа", "Lucrare suplimentară": "Дополнительная работа", "suplimentară": "доп.",
    "Nu există în Etape și manopere. Administratorul o adaugă acolo, la tipul de lucrare potrivit, apoi o găsești aici.":
        "Нет в «Этапах и операциях». Администратор добавит её туда, к нужному типу работы, и она появится здесь.",
    "Se facturează clinicii după ce e predată.": "Выставляется клинике после сдачи.", "Înapoi": "Назад",
    "Adaugă lucrarea": "Добавить работу", "Scrie lucrarea, ex. capă bruxism": "Напишите работу, напр. капа от бруксизма",
    "Caută lucrarea": "Найти работу", "Alte etape": "Другие этапы", "se face prima": "делается первой",
    "Celelalte lucrări din caz așteaptă până e gata aceasta": "Остальные работы ждут, пока эта будет готова",
    "✓ Toate etapele sunt finalizate.": "✓ Все этапы завершены.", "Altă etapă…": "Другой этап…", "sărită": "пропущен",
    "urmează": "следующий", "↻ Refacere": "↻ Переделка", "Refacere": "Переделка", "↻ refăcută": "↻ переделано",
    "refăcută, predau": "переделано, сдаю", "Debifează predarea": "Отменить сдачу", "Anulează preluarea": "Отменить взятие",
    "Trimite la refacere": "Отправить на переделку", "De ce se reface? ex. carcasă nu intră pe model": "Почему переделка? напр. каркас не садится на модель",
    "Refacerea se plătește tehnicianului": "Переделка оплачивается технику", "· refacerea nu se plătește": "· переделка не оплачивается",
    "· în refacere": "· на переделке", "Refaceri": "Переделки", "↻ Redeschide pentru refacere": "↻ Открыть заново для переделки",
    "Ce problemă este?": "В чём проблема?", "Trimite direct la etapa": "Отправить сразу на этап", "(opțional)": "(необязательно)",
    "— decid mai târziu —": "— решу позже —", "Redeschide cazul": "Открыть работу заново",
    "ex. s-a fisurat ceramica pe 21, nu se mai fixează bine…": "напр. треснула керамика на 21, плохо фиксируется…",
    "Departament Ceramică": "Отдел керамики", "Departament Proteze": "Отдел протезов",
    "Modele:": "Модели:", "modele": "модели", "Câte modele s-au printat": "Сколько моделей напечатано",
    # detalii
    "Detalii": "Детали", "Schimbă termenul / ora": "Изменить срок / время", "Acțiuni laborator": "Действия лаборатории",
    "Etapă": "Этап", "Mută": "Переместить", "Corecturi, anulare sau mesaj odată cu statusul…": "Исправления, отмена или сообщение вместе со статусом…",
    "Tehnician responsabil": "Ответственный техник", "Atribuie": "Назначить", "Consum material pe acest caz": "Расход материала на эту работу",
    "Plata mea pe acest caz": "Моя оплата за эту работу", "Se plătesc prin etapele bifate mai sus.": "Оплачиваются через отмеченные выше этапы.",
    "Manoperele tale pe acest caz": "Ваши операции по этой работе", "Ce ai lucrat la acest caz?": "Что вы делали в этой работе?",
    "Istoric": "История", "Caz creat": "Работа создана", "Comandă creată": "Заказ создан", "Implanturi": "Импланты",
    "✎ Solicită modificarea cazului": "✎ Запросить изменение работы", "Trimite administratorilor": "Отправить администраторам",
    "ex. Lucrarea e zirconiu pe bară de titan, nu coroane simple": "напр. Работа — цирконий на титановой балке, а не простые коронки",
    "Modificare solicitată": "Запрошено изменение", "Anulează cererea": "Отменить запрос", "Respinge cererea": "Отклонить запрос",
    "Cererea a fost trimisă administratorilor.": "Запрос отправлен администраторам.", "Scrie ce trebuie corectat.": "Напишите, что нужно исправить.",
    "Cererea de modificare a fost închisă.": "Запрос на изменение закрыт.",
    "Mesaj opțional pentru doctor": "Сообщение врачу (необязательно)", "Notă (opțional): ex. fisură la 21, verifică…": "Заметка (необязательно): напр. трещина на 21, проверить…",
    "Motiv (opțional)": "Причина (необязательно)", "Ce s-a constatat la probă, ce trebuie modificat…": "Что выявлено на примерке, что нужно изменить…",
    "Cazul este anulat.": "Работа отменена.", "Lucrarea a fost livrată.": "Работа сдана.",
    "Designul așteaptă aprobarea medicului. Lucrarea nu poate merge mai departe până nu e aprobată.":
        "Дизайн ждёт одобрения врача. Работа не пойдёт дальше, пока он не одобрен.",
    "maxilar": "верхняя челюсть", "mandibulă": "нижняя челюсть", "Design + producție (CAD)": "Дизайн + производство (CAD)",
    "Doar producție, din STL-ul clientului": "Только производство, из STL клиента", "Doar producție, din STL": "Только производство, из STL",
    "CAD (design + producție)": "CAD (дизайн + производство)", "STL (doar producție)": "STL (только производство)",
    "Design: laboratorul": "Дизайн: лаборатория", "Design: eu (STL)": "Дизайн: клиент (STL)",
    # CAM: șarje, comenzi primite
    "Verifici piesele scoase din mașină, bifezi ce e bun și apeși o singură dată": "Проверьте вынутые из печи изделия, отметьте годные и нажмите один раз",
    "Predau selectate": "Сдаю выбранные", "✓ Predau selectate": "✓ Сдаю выбранные", "Selectează tot": "Выбрать всё",
    "Azi predate:": "Сдано сегодня:", "· bifează ce ai terminat": "· отметьте, что закончили", "Șarje: verific și predau →": "Партии: проверяю и сдаю →",
    "De verificat": "На проверку", "Nicio comandă nouă de verificat.": "Новых заказов на проверку нет.", "Nu sunt comenzi": "Заказов нет",
    "✓ Dă în lucru": "✓ Запустить в работу", "Dă în lucru": "Запустить в работу", "Nu e comandă — arhivează": "Не заказ — в архив",
    "Arhivată (nu e comandă)": "В архиве (не заказ)", "(fără subiect)": "(без темы)", "(fără text)": "(без текста)",
    "⚠ fără fișiere": "⚠ без файлов", "↻ Verifică acum": "↻ Проверить сейчас", "Se citesc emailurile noi…": "Читаются новые письма…",
    "Am completat ce am putut din email — verifică și corectează.": "Заполнено из письма, что удалось — проверьте и исправьте.",
    "Unde intră lucrarea *": "Куда идёт работа *", "Expeditorul": "Отправитель", "Lucrări · cantitate": "Работы · количество",
    "Servicii · cantitate": "Услуги · количество", "+ încă": "+ ещё", "Doctor · clinică *": "Врач · клиника *",
    "Laborator · tehnician *": "Лаборатория · техник *", "Termen de livrare": "Срок сдачи", "Referința clientului": "Ссылка клиента",
    "Nu e cazul": "Не требуется", "← Comenzi primite": "← Входящие заказы", "Comenzi primite · email": "Входящие заказы · email",
    "Niciun client găsit.": "Клиенты не найдены.", "Caută după nume, laborator, telefon sau email": "Поиск по имени, лаборатории, телефону или email",
    "· doar pentru vizualizare": "· только просмотр", "· înregistrat de": "· зарегистрировал",
    # înregistrare caz (CAM)
    "Comandă nouă · 1LAB CAM": "Новый заказ · 1LAB CAM", "Completează pașii de mai jos.": "Заполните шаги ниже.",
    "1LAB CAM primește comanda imediat.": "1LAB CAM получает заказ сразу.", "Laborator *": "Лаборатория *", "Tehnician *": "Техник *",
    "— alege laboratorul întâi —": "— сначала выберите лабораторию —", "— alege tehnicianul —": "— выберите техника —", "— alege —": "— выбрать —",
    "Codul intern al laboratorului, ca să recunoască lucrarea.": "Внутренний код лаборатории, чтобы узнать работу.",
    "ex. codul pacientului sau nr. comenzii la laborator": "напр. код пациента или № заказа в лаборатории",
    "Termen de livrare · ora": "Срок сдачи · время", "Când trebuie să ajungă lucrarea la client (ora e opțională).": "Когда работа должна быть у клиента (время необязательно).",
    "Lucrările": "Работы", "Adaugă fiecare serviciu și scrie cantitatea (elemente, platforme, arcade…).": "Добавьте каждую услугу и укажите количество (элементы, платформы, дуги…).",
    "+ Adaugă altă lucrare": "+ Добавить ещё работу", "— alege lucrarea —": "— выберите работу —", "Șterge lucrarea": "Удалить работу",
    "Culoarea (discului / blank-ului) pentru lucrare.": "Цвет (диска / заготовки) для работы.", "Altă": "Другой",
    "Formă, preferințe estetice, ce să urmărim, urgență…": "Форма, эстетика, на что обратить внимание, срочность…",
    "Poți adăuga și alte fișiere după ce trimiți lucrarea.": "Другие файлы можно добавить после отправки.",
    "Trimite lucrarea în laborator": "Отправить работу в лабораторию", "Adaugă mesaj vocal": "Добавить голосовое",
    "Explicați cazul cu vocea, dacă e mai simplu decât în scris (maxim 5 minute).": "Объясните голосом, если так проще (максимум 5 минут).",
    "Motiv (opțional), ex. clientul are pacientul vineri": "Причина (необязательно), напр. у клиента пациент в пятницу",
    "Cazul urgent apare primul la laborator, marcat cu roșu. Alege și termenul.": "Срочная работа идёт первой, отмечена красным. Выберите и срок.",
    "Ora livrării": "Время сдачи",
    # 3D viewer
    "Toate bifate": "Все отмеченные", "Doar selectat": "Только выбранный", "Transparență": "Прозрачность", "Culori": "Цвета",
    "Culori reale": "Реальные цвета", "Culorile din programul de scanare (PLY / OBJ color)": "Цвета из программы сканирования (PLY / OBJ color)",
    "Etichete dinți": "Номера зубов", "Sus": "Сверху", "Lateral": "Сбоку", "Dedesubt": "Снизу", "Centrează": "Центрировать",
    "⤢ Ecran mare": "⤢ Большой экран", "Caută: 14, inlay…": "Поиск: 14, inlay…", "✓ Toate": "✓ Все",
    "⬇ Descarcă bifate (.zip)": "⬇ Скачать отмеченные (.zip)", "pe rând": "по одному", "⚠ nu se poate deschide": "⚠ не открывается",
    "Se arhivează…": "Архивация…", "Nu s-au putut descărca toate fișierele.": "Не удалось скачать все файлы.",
    "DESIGN CAD": "ДИЗАЙН CAD", "ARCADA SUPERIOARĂ": "ВЕРХНЯЯ ДУГА", "ARCADA INFERIOARĂ": "НИЖНЯЯ ДУГА", "ALTE FIȘIERE": "ДРУГИЕ ФАЙЛЫ",
    " · Click pe model = îl alegi în listă": " · Клик по модели — выбрать в списке",
    # app.js
    "Se încarcă…": "Загрузка…", "Se salvează…": "Сохранение…", "fără conexiune": "нет соединения",
    "Browserul nu permite înregistrarea": "Браузер не поддерживает запись",
    "Nu am acces la microfon. Permite microfonul pentru 1lab.md din setările browserului.": "Нет доступа к микрофону. Разрешите микрофон для 1lab.md в настройках браузера.",
    # diverse
    "Etapa a fost debifată.": "Отметка этапа снята.", "Manopera a fost ștearsă.": "Операция удалена.",
    "Încarcă întâi fișierele de producție (STL / constructionInfo) la „Fișiere”, tip „Design (laborator)”, apoi predă etapa.":
        "Сначала загрузите файлы для производства (STL / constructionInfo) в «Файлы», тип «Дизайн (лаборатория)», затем сдайте этап.",
    "Doar cine a bifat etapa (sau administratorul) o poate debifa.": "Снять отметку может только тот, кто её поставил (или администратор).",
    "Doar cine a preluat etapa (sau administratorul) poate anula preluarea.": "Отменить взятие может только тот, кто взял этап (или администратор).",
    "Scrie un mesaj sau atașează fișiere.": "Напишите сообщение или прикрепите файлы.", "Am adăugat la caz.": "Добавлено в работу.",
    "Renunță": "Отмена", "Continuă": "Продолжить", "Închide": "Закрыть", "Confirmă": "Подтвердить", "Tipărește": "Печать",
    "Pagina nu există.": "Страница не найдена.", "Nu ai acces la această pagină.": "Нет доступа к этой странице.",
}

# Denumirile lucrărilor, etapelor, manoperelor: glosar (frazele mai lungi primele).
GLOSS = [
    ("coroană zirconiu monolit", "коронка из монолитного циркония"), ("coroană zirconiu stratificat", "коронка из циркония с керамикой"),
    ("glazurare zirconiu monolit", "глазурование монолитного циркония"), ("frezare + sinterizare zirconiu", "фрезеровка + спекание циркония"),
    ("pe carcasă din zirconiu", "на циркониевом каркасе"), ("model / soclare", "модель / цоколёвка"),
    ("separare structură în blender", "разделение конструкции в Blender"), ("separare blender", "разделение в Blender"),
    ("producție cam", "производство CAM"), ("creare model", "изготовление модели"), ("design cad", "дизайн CAD"),
    ("modelare cad", "CAD-моделирование"), ("model printat 3d", "печатная модель 3D"), ("model printat", "печатная модель"),
    ("machetă printată", "печатный макет"), ("carcas oxid de zirconiu", "каркас из оксида циркония"),
    ("carcasă din zirconiu", "каркас из циркония"), ("carcasă", "каркас"), ("carcas", "каркас"),
    ("stratificare ceramică", "нанесение керамики"), ("stratificare", "нанесение"), ("finisare", "финишная обработка"),
    ("pictare și glazură", "покраска и глазурование"), ("pictare + glazurare", "покраска + глазурование"),
    ("glazurare", "глазурование"), ("glazură", "глазурь"), ("pictare", "покраска"),
    ("zirconiu multilayer", "цирконий multilayer"), ("zirconiu monolit", "монолитный цирконий"),
    ("zirconiu stratificat", "цирконий с керамикой"), ("oxid de zirconiu", "оксид циркония"), ("zirconiu", "цирконий"),
    ("coroană", "коронка"), ("coroane", "коронки"), ("pe implant", "на импланте"), ("pe implanturi", "на имплантах"),
    ("fațetă", "винир"), ("fațete", "виниры"), ("proteză totală acrilică", "полный акриловый протез"), ("proteză", "протез"),
    ("proteze", "протезы"), ("gutieră chirurgicală", "хирургический шаблон"), ("gutieră frezată", "фрезерованная капа"),
    ("gutieră", "капа"), ("capă bruxism", "капа от бруксизма"), ("wax-up digital", "цифровой wax-up"),
    ("soclare", "цоколёвка"), ("ghipsare", "гипсовка"), ("frezare", "фрезеровка"), ("sinterizare", "спекание"),
    ("printare", "печать"), ("printat", "печатный"), ("bară cu pini", "балка с пинами"), ("bară simplă", "простая балка"),
    ("bară", "балка"), ("titan frezat", "фрезерованный титан"), ("titan", "титан"), ("capă", "колпачок"),
    ("sinterizată", "спечённый"), ("metal", "металл"), ("neprelucrată", "необработанный"), ("prelucrată", "обработанный"),
    ("prelucrare", "обработка"), ("scheletată", "бюгельный протез"), ("schelet", "каркас бюгеля"),
    ("arcada inferioară", "нижняя дуга"), ("arcada superioară", "верхняя дуга"), ("arcadă", "дуга"),
    ("litiu disilicat", "дисиликат лития"), ("disilicat de litiu", "дисиликата лития"),
    ("lingură individuală", "индивидуальная ложка"), ("șablon de ocluzie", "прикусной шаблон"),
    ("montare dinți", "постановка зубов"), ("probă la medic", "примерка у врача"), ("polimerizare", "полимеризация"),
    ("planificare", "планирование"), ("scanare", "скан"), ("ghid", "шаблон"), ("montare bucșe", "установка втулок"),
    ("lipire pe ti-base", "фиксация на Ti-base"), ("analog + gingie", "аналог + десна"), ("gingie", "десна"),
    ("pregătire fișier", "подготовка файла"), ("abutment individual", "индивидуальный абатмент"), ("abutment", "абатмент"),
    ("premill", "premill"), ("transparent", "прозрачный"), ("ceramică", "керамика"), ("ceramica", "керамика"),
    ("departament", "отдел"), ("model", "модель"), ("modele", "модели"), ("element", "элемент"), ("platformă", "платформа"),
    ("platforme", "платформы"), ("machetă", "макет"), ("provizorie", "временная"), ("provizoriu", "временный"),
    ("acrilat", "акрил"), ("acrilică", "акриловая"), ("inlay", "вкладка"), ("onlay", "накладка"), ("structură", "конструкция"),
    ("superior", "верхний"), ("inferior", "нижний"), ("verificare", "проверка"), ("control", "контроль"),
    ("în blender", "в Blender"), ("și", "и"), ("pe", "на"), ("din", "из"), ("cu", "с"),
]
_GL = [(re.compile(r"(?<![\w-])" + re.escape(a) + r"(?![\w-])", re.I), b) for a, b in sorted(GLOSS, key=lambda x: -len(x[0]))]
_GLOSS_KEYS = re.compile(r"(?<![\w-])(" + "|".join(re.escape(a) for a, _ in GLOSS if len(a) > 3) + r")(?![\w-])", re.I)

UNITS = {"dinte": "зуб.", "dinți": "зуб.", "element": "эл.", "elemente": "эл.", "bucată": "шт.", "bucăți": "шт.",
         "arcadă": "дуг.", "arcade": "дуг.", "platformă": "плат.", "platforme": "плат.", "model": "мод.", "modele": "мод.", "caz": "раб."}
MONTHS = {"ianuarie": "январь", "februarie": "февраль", "martie": "март", "aprilie": "апрель", "mai": "май", "iunie": "июнь",
          "iulie": "июль", "august": "август", "septembrie": "сентябрь", "octombrie": "октябрь", "noiembrie": "ноябрь", "decembrie": "декабрь"}


def gloss(name):
    """Traduce o denumire (lucrare/etapă) după glosar; întoarce None dacă nu conține niciun termen cunoscut."""
    if not name or not _GLOSS_KEYS.search(name):
        return None
    out = name
    for rx, ru in _GL:
        out = rx.sub(lambda m, ru=ru: "\x01" + ru + "\x02", out)
    out = out.replace("\x01", "").replace("\x02", "")
    return out[:1].upper() + out[1:] if name[:1].isupper() else out


def _plain(t):
    if t in UI:
        return UI[t]
    return None


def _gl(t):
    if len(t) <= 90 and not re.search(r"[.!?:]$", t):   # propozițiile scrise de oameni nu se ating
        g = gloss(t)
        if g:
            return g
    return None


PATTERNS = []


def pat(rx):
    def deco(fn):
        PATTERNS.append((re.compile(rx, re.S), fn))
        return fn
    return deco


@pat(r"^(\d+) rezultate?$")
def _p1(m): return f"{m.group(1)} результ."


@pat(r"^(\d+) (dinte|dinți|element|elemente|bucată|bucăți|arcadă|arcade|platformă|platforme|model|modele|caz)$")
def _p2(m): return f"{m.group(1)} {UNITS[m.group(2)]}"


@pat(r"^(.+) \((\d+)/(\d+)\)$")
def _p3(m): return f"{tr(m.group(1))} ({m.group(2)}/{m.group(3)})"


@pat(r"^(.+) ×(\d+)$")
def _p4(m): return f"{tr(m.group(1))} ×{m.group(2)}"


@pat(r"^(→|←) (.+)$")
def _p5(m): return f"{m.group(1)} {tr(m.group(2))}"


@pat(r"^Status: (.+) → (.+)$")
def _p6(m): return f"Статус: {tr(m.group(1))} → {tr(m.group(2))}"


@pat(r"^Pacient (.+?) · (.+?)\s*· termen$")
def _p7(m): return f"Пациент {m.group(1)} · {tr(m.group(2))} · срок"


@pat(r"^(.+) · (1lab\.md|1LAB|1LAB CAM)$")
def _p8(m): return f"{tr(m.group(1))} · {m.group(2)}"


@pat(r"^(Tehnician|Recepție|Administrator)( · .+)$")
def _p9(m): return {"Tehnician": "Техник", "Recepție": "Ресепшн", "Administrator": "Администратор"}[m.group(1)] + m.group(2)


@pat(r"^(\S+@\S+) · Tehnician$")
def _p10(m): return f"{m.group(1)} · Техник"


@pat(r"^(\w+) (\d{4}) · (.+) · (\d+) rânduri?$")
def _p11(m): return f"{MONTHS.get(m.group(1).lower(), m.group(1))} {m.group(2)} · {m.group(3)} · {m.group(4)} строк"


@pat(r"^Modele 3D \(STL/PLY/OBJ\) · (\d+)$")
def _p12(m): return f"3D-модели (STL/PLY/OBJ) · {m.group(1)}"


@pat(r"^CBCT / DICOM · (\d+)$")
def _p13(m): return f"КЛКТ / DICOM · {m.group(1)}"


@pat(r"^· de la (.+?), (.+)$")
def _p14(m): return f"· от {tr(m.group(1))}, {m.group(2)}"


@pat(r"^(.+) \(eu\)$")
def _p15(m): return f"{m.group(1)} (я)"


@pat(r"^(.+) · \+(\d+) lucrări$")
def _p16(m): return f"{tr(m.group(1))} · +{m.group(2)} работ"


@pat(r"^⏳ așteaptă: (.+)$")
def _p17(m): return f"⏳ ждёт: {tr(m.group(1))}"


@pat(r"^Manopere · (.+)$")
def _p18(m): return f"Операции · {m.group(1)}"


@pat(r"^Manoperă înregistrată: (.+)$")
def _p19(m): return f"Операция записана: {tr(m.group(1))}"


@pat(r"^✓ Predat: (.+)$")
def _p20(m): return f"✓ Сдано: {tr(m.group(1))}"


@pat(r"^Ai preluat lucrarea la „(.+)”\. Când termini, bifează „Predat”\.$")
def _p21(m): return f"Вы взяли работу на этапе «{tr(m.group(1))}». Когда закончите, отметьте «Сдал»."


@pat(r"^„(.+)” a fost sărită\.$")
def _p22(m): return f"«{tr(m.group(1))}» пропущен."


@pat(r"^Etapa „(.+)” a fost debifată\.$")
def _p23(m): return f"Отметка этапа «{tr(m.group(1))}» снята."


@pat(r"^Lucrarea e acum la etapa „(.+)”\. Etapele se preiau și se predau în ordine\.$")
def _p24(m): return f"Работа сейчас на этапе «{tr(m.group(1))}». Этапы берутся и сдаются по порядку."


@pat(r"^„(.+)” așteaptă să fie gata „(.+)”\. Se poate prelua după ce aceea e predată\.$")
def _p25(m): return f"«{tr(m.group(1))}» ждёт готовности «{tr(m.group(2))}». Можно взять после её сдачи."


@pat(r"^Etapa „(.+)” se reface\. Lucrarea e din nou la (.+)\.$")
def _p26(m): return f"Этап «{tr(m.group(1))}» переделывается. Работа снова на «{tr(m.group(2))}»."


@pat(r"^Refacere: (.+)$")
def _p27(m): return f"Переделка: {tr(m.group(1))}"


@pat(r"^(Preluat|Predat|Sărit): (.+)$")
def _p28(m): return {"Preluat": "Взял", "Predat": "Сдал", "Sărit": "Пропущен"}[m.group(1)] + ": " + tr(m.group(2))


@pat(r"^Încărcate (\d+) fișiere$")
def _p29(m): return f"Загружено файлов: {m.group(1)}"


@pat(r"^Se încarcă (\d+)% · (.+)$")
def _p30(m): return f"Загрузка {m.group(1)}% · {m.group(2)}"


@pat(r"^Cazul (.+) a fost creat\.$")
def _p31(m): return f"Работа {m.group(1)} создана."


@pat(r"^Pacient (.+)$")
def _p32(m): return f"Пациент {tr(m.group(1))}"


@pat(r"^termen(.*)$")
def _p33(m): return f"срок{m.group(1)}"


@pat(r"^fixare la(.*)$")
def _p34(m): return f"фиксация в{m.group(1)}"


@pat(r"^(.+) · (.+)$")
def _p_dot(m):
    parts = m.group(0).split(" · ")
    out = [tr(p) for p in parts]
    return " · ".join(out) if out != parts else None


@pat(r"^(.+) \+ (.+)$")
def _p_plus(m):
    parts = m.group(0).split(" + ")
    out = [tr(p) for p in parts]
    return " + ".join(out) if out != parts else None


@pat(r"^(.+) — (.+)$")
def _p_dash(m):
    a, b = m.group(1), m.group(2)
    ta, tb = tr(a), tr(b)
    return f"{ta} — {tb}" if (ta, tb) != (a, b) else None


def tr(t):
    """Un text (fără spații la capete) → rusă, sau textul neschimbat."""
    if not t:
        return t
    p = _plain(t)
    if p is not None:
        return p
    for rx, fn in PATTERNS:
        m = rx.match(t)
        if m:
            r = fn(m)
            if r is not None:
                return r
    g = _gl(t)
    return g if g is not None else t


def _tr_ws(raw):
    s = raw.strip()
    if not s or not re.search(r"[A-Za-zĂÂÎȘȚăâîșț]", s):
        return raw
    out = tr(_html.unescape(s))
    if out == _html.unescape(s):
        return raw
    i = raw.index(s[0])
    return raw[:i] + _html.escape(out, quote=False) + raw[i + len(s):]


_SKIP = re.compile(r"(<(script|style|pre)\b.*?</\2\s*>)", re.S | re.I)
_TA = re.compile(r"(<textarea\b[^>]*>)(.*?)(</textarea\s*>)", re.S | re.I)
_TEXT = re.compile(r">([^<>]+)<")
_ATTR = re.compile(r'\b(placeholder|title|aria-label|data-confirm)="([^"]*)"')
_VAL = re.compile(r'(<option\b[^>]*>)([^<]+)(</option>)')


def _tr_attr(m):
    v = _html.unescape(m.group(2)).strip()
    out = tr(v)
    return m.group(0) if out == v else f'{m.group(1)}="{_html.escape(out)}"'


def _chunk(h):
    keep = []

    def _ta(m):
        keep.append(m.group(2))
        return _ATTR.sub(_tr_attr, m.group(1)) + f"\x03{len(keep) - 1}\x03" + m.group(3)
    h = _TA.sub(_ta, h)
    h = _chunk2(h)
    return re.sub(r"\x03(\d+)\x03", lambda m: keep[int(m.group(1))], h)


def _chunk2(h):
    h = _TEXT.sub(lambda m: ">" + _tr_ws(m.group(1)) + "<", h)
    return _ATTR.sub(_tr_attr, h)


def translate_html(h):
    """Toată pagina, fără scripturi/stiluri/câmpuri de text (acolo e ce au scris oamenii)."""
    parts = _SKIP.split(h)
    out, i = [], 0
    while i < len(parts):
        out.append(_chunk(parts[i]))
        if i + 1 < len(parts):
            out.append(parts[i + 1])
        i += 3
    res = "".join(out)
    return res.replace('<html lang="ro"', '<html lang="ru"', 1)


def client_dict():
    """Pentru textele puse de JavaScript după încărcare (vizualizatorul 3D, încărcarea fișierelor)."""
    return json.dumps(UI, ensure_ascii=False)
