#!/usr/bin/env python3
"""Режим частей в Telegram — то же, что на странице, без сети и без Colab.

Проверяем на живом App (Telegram и запуск машины подменены):
  1. длинная книга при включённом режиме частей режется сразу, без вопроса (режим и порог — уже
     ответ из админки); короткая книга и режим «целиком» не режутся;
  2. задание, ждавшее ответа до обновления: «нет» — книга идёт одним файлом, машина её не режет (--max-hours 0); «да» — нарезка и части;
     повторное нажатие говорит «уже решено», а не запускает второй раз;
  3. готовая часть — «часть k из N готова» и что дальше; упавшая в первый раз — бот повторяет сам,
     без общего «не собралась»;
  4. упавшая дважды — цепочка стоит ПО-НАСТОЯЩЕМУ: следующие части не запускаются; в сообщении
     кнопки «повторить часть» / «нет» / «продолжить генерацию»; «повторить» поднимает цепочку;
  5. сбой сборки книги — ОДНО сообщение с кнопкой «собрать книгу», а не по сообщению на круг;
  6. страница: «повторить» у части — повтор в цепочке, а не новая книга; кнопки ждавшей ответа книги есть и там.
"""
import os
import pathlib
import sys
import tempfile
import time
import zipfile

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "bot"))

import bot as botmod             # noqa: E402
import chains as chains_mod      # noqa: E402
import profiles as profiles_mod  # noqa: E402
import settings as settings_mod  # noqa: E402
import tgapi                     # noqa: E402
import web as webmod             # noqa: E402
from jobs import Jobs            # noqa: E402

results = []


def check(name: str, ok: bool, extra: str = "") -> None:
    results.append((name, bool(ok)))
    print(f"  {'✓' if ok else '✗'} {name}{(' — ' + extra) if extra and not ok else ''}")


class FakeBot:
    def __init__(self):
        self.sent = []

    def send(self, chat_id, text, preview=False, buttons=None, menu=None):
        self.sent.append((text, tgapi.keyboard(buttons) if buttons else ""))
        return True

    def answer(self, query_id, text=""):
        pass


def make_epub(path: pathlib.Path, chars: int) -> pathlib.Path:
    """Книга с заданным объёмом текста: по нему бот и оценивает длительность."""
    text = ("Он шёл по дороге и думал о своём. " * (chars // 34 + 1))[:chars]
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("META-INF/container.xml", '<container><rootfiles><rootfile full-path="OPS/c.opf"/>'
                                             '</rootfiles></container>')
        z.writestr("OPS/c.opf", '<package><manifest><item id="a" href="a.xhtml" media-type="application/'
                                'xhtml+xml"/></manifest><spine><itemref idref="a"/></spine></package>')
        z.writestr("OPS/a.xhtml", f"<html><body><p>{text}</p></body></html>")
    return path


CHAT = "555"
work = pathlib.Path(tempfile.mkdtemp(prefix="parts-tg-"))
botmod.PIPELINE = HERE / "pipeline"                    # нарезка — заглушка из tests/pipeline
app = botmod.App.__new__(botmod.App)
app.bot = FakeBot()
app.jobs = Jobs(work / "data", HERE / "pipeline", max_jobs=1, env=dict(os.environ))
app.state = {"offset": 0, "owner": CHAT, "seen": []}
app.menu_chats = set()
app.settings = settings_mod.Settings(work / "data" / "settings.json")
app.chains = chains_mod.Chains(work / "data")
# Профили выключены (вход лежит не в …/colab-cli): после двух сбоев круг профилей сразу пройден.
app.profiles = profiles_mod.Profiles(work / "colab-config", count=lambda: app.settings.profiles)
app.in_background = lambda chat_id, task, title: (lambda answer: answer and app.bot.send(chat_id, answer))(task())
started = []


def fake_start(job, book, gpu="T4", drive_dir="", max_hours=7.0, extra=None, secrets=None):
    """Вместо машины: запоминаем, ЧТО запустили бы, и ставим задание «в работу»."""
    started.append({"job": job.id, "book": str(book), "max_hours": max_hours, "extra": extra or []})
    job.meta["status"] = "running"
    job.save()


app.jobs.start = fake_start


def press(data: str) -> list:
    app.bot.sent = []
    app.on_button({"id": "q", "data": data, "message": {"message_id": 1, "chat": {"id": CHAT}}})
    return app.bot.sent


def said(messages, *needles) -> bool:
    return any(all(needle in text for needle in needles) for text, _ in messages)


long_book = make_epub(work / "long.epub", 40000)        # ≈0.8 ч при 14 знаках в секунду
short_book = make_epub(work / "short.epub", 3000)

# ── 1. режим частей в настройках — режем без вопроса ───────────────────────
app.settings.update({"mode": "parts", "parts_hours": "0.5", "drive": "on"})
auto = app.jobs.add("long.epub", CHAT, long_book)
app.bot.sent = []
asked = app.ask_split(auto, long_book)
check("длинная книга при режиме частей: бот не спрашивает, а сразу режет",
      not asked and app.jobs.by_id(auto.id).meta.get("split") == "parts"
      and said(app.bot.sent, "Режу на части", "в настройках")
      and not any("whole:" in markup for _, markup in app.bot.sent), str(app.bot.sent))
app.launch(app.jobs.by_id(auto.id))
auto_chain = app.chains.by_id(app.jobs.by_id(auto.id).meta.get("chain") or "")
check("и запуск сразу режет её на части — как после ответа «да»",
      auto_chain is not None and len(auto_chain.parts) == 2, str(app.jobs.by_id(auto.id).meta))
short_job = app.jobs.add("short.epub", CHAT, short_book)
check("короткая книга идёт как есть", not app.ask_split(short_job, short_book)
      and not app.jobs.by_id(short_job.id).meta.get("split"))
app.settings.update({"mode": "book", "parts_hours": "0.5", "drive": "on"})
other = app.jobs.add("long2.epub", CHAT, long_book)
check("в режиме «целиком» книга не режется", not app.ask_split(other, long_book)
      and not app.jobs.by_id(other.id).meta.get("split"))
app.settings.update({"mode": "parts", "parts_hours": "0.5", "drive": "on"})


def waiting_answer(book):
    """Задание, которое ждало ответа «резать ли» ещё до обновления: кнопки должны его решать."""
    item = app.jobs.add("long.epub", CHAT, book)
    item.meta.update({"status": "choice", "hours_estimate": 0.8,
                      "note": "ждёт ответа: резать на части или одним файлом"})
    item.save()
    return item


job = waiting_answer(long_book)
check("ждавшая ответа книга видна в «Статусе» вместе с кнопками",
      said(press("status"), "ждёт ответа") and any(f"cut:{job.id}" in markup for _, markup in app.bot.sent))

# ── 2. ответы ───────────────────────────────────────────────────────────────
answer = press(f"whole:{job.id}")
check("«нет» — книга одним файлом", said(answer, "одним файлом"), str(answer))
check("и машина её не режет: --max-hours 0",
      started and started[-1]["job"] == job.id and started[-1]["max_hours"] == 0, str(started))
check("повторное нажатие не запускает второй раз", said(press(f"whole:{job.id}"), "уже решено")
      and len([s for s in started if s["job"] == job.id]) == 1)

cut_job = waiting_answer(long_book)
answer = press(f"cut:{cut_job.id}")
chain = app.chains.by_id(app.jobs.by_id(cut_job.id).meta.get("chain") or "")
check("«да» — книга режется на части", said(answer, "режу на части") and chain is not None
      and len(chain.parts) == 2, str(answer))
part_jobs = [app.jobs.by_id(part["job_id"]) for part in chain.parts]

# ── 3. часть готова / упала в первый раз ────────────────────────────────────
first = part_jobs[0]
first.meta.update({"status": "done", "result": str(work / "part1.zip"), "started": 0, "finished": 60})
first.save()
app.bot.sent = []
app.report(first)
check("готовая часть: «часть 1 из 2 готова» и что дальше",
      said(app.bot.sent, "часть 1", "из 2 готова", "Дальше — часть 2"), str(app.bot.sent))
check("про готовую часть нет общих слов про Google Drive", not said(app.bot.sent, "Drive"))
app.chains_pass()

second = part_jobs[1]
second.meta.update({"status": "failed", "note": "все машины заняты"})
second.save()
app.bot.sent = []
app.report(second)
check("упавшая часть не получает общего «не собралась»", not said(app.bot.sent, "не собралась"),
      str(app.bot.sent))
app.chains_pass()
check("упавшую в первый раз часть бот повторяет сам и пишет об этом",
      said(app.bot.sent, "повторяю её сам") and app.jobs.by_id(second.id).status == "queued")

# ── 4. упала дважды: цепочка стоит по-настоящему ────────────────────────────
three = app.jobs.add("long.epub", CHAT, long_book)           # третья книга — та же схема, 3 части
three.meta.update({"status": "queued"})
three.save()
chain3 = app.chains.create(long_book, "Трёхчастная", CHAT, 0.5)
chain3.meta["job"] = three.id
chain3.set_parts([{"index": i, "total": 3, "title": f"Трёхчастная — часть {i} из 3",
                   "epub": str(long_book), "hours": 0.3} for i in (1, 2, 3)])
jobs3 = []
for part in chain3.parts:
    item = app.jobs.add(part["title"], CHAT, long_book)
    item.meta.update({"chain": chain3.id, "part_index": part["index"], "parts_total": 3})
    item.save()
    part["job_id"] = item.id
    jobs3.append(item)
chain3.save()
three.meta.update({"status": "waiting", "chain": chain3.id})
three.save()
jobs3[0].meta.update({"status": "done", "result": str(work / "p1.zip")})
jobs3[0].save()
jobs3[1].meta.update({"status": "failed", "note": "сессия оборвалась"})
jobs3[1].save()
chain3.parts[1]["retries"] = 1                                # первый повтор уже был
chain3.save()
app.bot.sent = []
app.chains_pass()
chain3 = app.chains.by_id(chain3.id)
held_message = app.bot.sent
check("часть упала дважды — цепочка остановлена", chain3.status == chains_mod.FAILED, chain3.summary())
check("следующая часть придержана и в очередь не попадёт",
      app.jobs.by_id(jobs3[2].id).status == chains_mod.PART_HELD)
app.chains_pass()
check("и после следующего круга она по-прежнему придержана",
      app.jobs.by_id(jobs3[2].id).status == chains_mod.PART_HELD
      and app.chains.by_id(chain3.id).parts[2]["status"] == chains_mod.PART_HELD)
check("сообщение: причина и вопрос «повторить часть?»",
      said(held_message, "упала дважды", "сессия оборвалась", "Повторить часть?"), str(held_message))
check("под сообщением кнопки «повторить часть», «нет», «продолжить генерацию», «журнал»",
      any(f"part_retry:{jobs3[1].id}" in markup and "chain_continue:" in markup and "menu" in markup
          and "log:" in markup for _, markup in held_message), str(held_message))
answer = press(f"part_retry:{jobs3[1].id}")
check("«повторить часть» поднимает цепочку с этой части", said(answer, "продолжаю с части 2")
      and app.jobs.by_id(jobs3[1].id).status == "queued" and app.jobs.by_id(jobs3[2].id).status == "queued"
      and app.chains.by_id(chain3.id).status == chains_mod.RUNNING, str(answer))
check("повтор уже идущей части ничего не ломает", said(press(f"part_retry:{jobs3[1].id}"), "уже в работе"))

# ── 5. сбой сборки книги — одно сообщение ───────────────────────────────────
for item in jobs3:
    item.meta.update({"status": "done", "result": str(work / "p.zip")})
    item.save()
final = app.jobs.add("Трёхчастная — сборка книги", CHAT, long_book)
final.meta.update({"status": "failed", "note": "стык не сходится", "chain": chain3.id, "glue": True})
final.save()
chain3 = app.chains.by_id(chain3.id)
chain3.meta["final_job"] = final.id
chain3.save()
app.bot.sent = []
for _ in range(3):
    app.chains_pass()
glue_messages = [text for text, _ in app.bot.sent if "сборка книги не удалась" in text]
check("сбой сборки — одно сообщение за три круга, а не три", len(glue_messages) == 1, str(app.bot.sent))
check("под ним кнопка «собрать книгу»", any(f"chain_glue:{chain3.id}" in markup for _, markup in app.bot.sent))

# ── 6. страница — то же самое ───────────────────────────────────────────────
page = webmod.WebApp(app.jobs, launch=app.launch, settings=app.settings, chains=app.chains,
                     continue_chain=app.continue_chain, glue=app.glue_chain, ask_split=app.ask_split,
                     choose_split=app.choose_split, retry_part=app.retry_part)
lone = app.jobs.add("Одна — часть 1 из 2", CHAT, long_book)
chain4 = app.chains.create(long_book, "Одна", CHAT, 0.5)
chain4.set_parts([{"index": 1, "total": 2, "title": "Одна — часть 1 из 2", "epub": str(long_book), "hours": 0.3},
                  {"index": 2, "total": 2, "title": "Одна — часть 2 из 2", "epub": str(long_book), "hours": 0.3}])
chain4.parts[0]["job_id"] = lone.id
chain4.parts[0]["status"] = chains_mod.PART_FAILED
chain4.save()
lone.meta.update({"status": "failed", "chain": chain4.id, "part_index": 1})
lone.save()
before = len(app.jobs.load())
page.route("POST", f"/repeat/{lone.meta['session']}")
check("страница: «повторить» у части — повтор в цепочке, а не новая книга",
      len(app.jobs.load()) == before and app.jobs.by_id(lone.id).status == "queued",
      f"заданий было {before}, стало {len(app.jobs.load())}")
asking = waiting_answer(long_book)
# Строку именно этого задания: в списке по 10 оно может оказаться и на второй странице.
html_page = page.job_row(app.jobs.by_id(asking.id))
check("страница: у ждущей книги те же две кнопки", f"/choice/{asking.meta['session']}/cut" in html_page
      and f"/choice/{asking.meta['session']}/whole" in html_page)
page.route("POST", f"/choice/{asking.meta['session']}/whole")
check("страница: ответ «одним файлом» запускает книгу без нарезки",
      started[-1]["job"] == asking.id and started[-1]["max_hours"] == 0)

# ── 7. сторож зависаний ─────────────────────────────────────────────────────
stopped = []
app.jobs.stop = lambda job: stopped.append(job.id)
check("порог зависания по умолчанию — 30 минут", settings_mod.DEFAULTS["stall_minutes"] == 30
      and "30 мин без движения" in app.settings.summary(), app.settings.summary())
alive = app.jobs.add("alive.epub", CHAT, short_book)
alive.meta.update({"status": "running", "started": __import__("time").time()})
alive.save()
alive.log_line("сегмент 10/200")
hung = app.jobs.add("hung.epub", CHAT, short_book)
hung.meta.update({"status": "running", "started": __import__("time").time() - 3 * 3600})
hung.save()
old = __import__("time").time() - 45 * 60
os.utime(hung.log, (old, old))
app.bot.sent = []
app.watchdog()
check("живую сборку (журнал растёт) сторож не трогает", alive.id not in stopped
      and app.jobs.by_id(alive.id).status == "running")
check("сборку без движения 45 мин сторож гасит, освобождает машину и повторяет сам", hung.id in stopped
      and app.jobs.by_id(hung.id).status == "queued" and "зависла" in app.jobs.by_id(hung.id).tail())
check("и пишет предупреждение и что повторяет на том же профиле",
      said(app.bot.sent, "нет движения", "зависла") and said(app.bot.sent, "Повторяю на том же профиле"),
      str(app.bot.sent))

# Сборка книги — не повод гасить: ffmpeg молчит часами по делу, ускоритель при этом не занят.
book_final = app.jobs.add("book.epub", CHAT, short_book)
book_final.meta.update({"status": "running", "glue": True, "chain": chains_mod.ID_SAMPLE
                        if hasattr(chains_mod, "ID_SAMPLE") else "20260101-000000-0000",
                        "started": old})
book_final.save()
book_final.log_line("Громкость по всей книге: мерю роли")
os.utime(book_final.log, (old, old))
stopped.clear()
app.watchdog()
check("сборку книги сторож не гасит, даже если журнал молчит 45 минут: ускоритель не занят",
      book_final.id not in stopped and app.jobs.by_id(book_final.id).status == "running",
      str(stopped))
hung = app.jobs.by_id(hung.id)
hung.meta.update({"status": "running", "started": old})
hung.save()
os.utime(hung.log, (old, old))
app.bot.sent = []
app.watchdog()
check("зависла второй раз — пауза с кнопкой «продолжить» (профиль один, круг пройден)",
      app.jobs.by_id(hung.id).status == "paused"
      and any(f"resume:{hung.meta['session']}" in markup for _, markup in app.bot.sent), str(app.bot.sent))
again = app.jobs.add("hung2.epub", CHAT, short_book)
again.meta.update({"status": "running", "started": old})
again.save()
os.utime(again.log, (old, old))
app.settings.update({"mode": "parts", "parts_hours": "0.5", "drive": "on", "stall_minutes": "0"})
app.watchdog()
check("порог 0 — сторож выключен", again.id not in stopped)
check("неверный порог админка не принимает",
      "не изменены" in app.settings.update({"mode": "parts", "parts_hours": "0.5", "stall_minutes": "2"}))

# ── 8. местная сборка книги жива, даже когда в образе есть tmux ─────────────
import subprocess as _sp
real = Jobs(work / "local-data", HERE / "pipeline", max_jobs=1, env=dict(os.environ))
real.has_tmux = True                                   # как в контейнере
local_job = real.add("сборка книги", CHAT, short_book)
script = work / "slow.py"
script.write_text("import time; time.sleep(3)", encoding="utf-8")
real.start_local(local_job, script, [])
check("местная сборка книги считается живой и при tmux в образе", real.alive(real.by_id(local_job.id)))
real.refresh()
check("и не падает с «архива нет», пока идёт", real.by_id(local_job.id).status == "running")
__import__("time").sleep(4)
check("а когда процесс закончился — завершается", not real.alive(real.by_id(local_job.id)))

# ── 9. нарезка не удалась: причина в журнале задания и в сообщении ─────────
def broken_shrink(python, pipeline, book, out, hours, log, env=None):
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("собираю манифест (CPU, без GPU)…\nTraceback (most recent call last):\n"
                   "  File \"prepare_qwen.py\", line 52, in read_source\n"
                   "ModuleNotFoundError: No module named 'bs4'\n", encoding="utf-8")
    return 1, {}


real_shrink, chains_mod.shrink_step = chains_mod.shrink_step, broken_shrink
split_job = app.jobs.add("broken.epub", CHAT, long_book)
broken_chain = app.chains.create(long_book, "Сломанная", CHAT, 0.5)
broken_chain.meta["job"] = split_job.id
broken_chain.save()
app.bot.sent = []
app.split_chain(broken_chain, split_job)
chains_mod.shrink_step = real_shrink
check("сбой нарезки: причина в сообщении Telegram", said(app.bot.sent, "не удалась", "No module named 'bs4'"),
      str(app.bot.sent))
check("и конец журнала нарезки — в журнале задания (его показывает кнопка «журнал»)",
      "No module named 'bs4'" in app.jobs.by_id(split_job.id).tail()
      and "bs4" in app.jobs.by_id(split_job.id).meta["note"])

# ── 10. книгу после упавшей нарезки начали заново: на странице одна плашка ───
dup_book = make_epub(work / "dup.epub", 40000)
old_chain = app.chains.create(dup_book, "Дубль", CHAT, 0.5)
old_chain.meta.update({"status": chains_mod.FAILED, "note": "нарезка на части не удалась"})
old_chain.save()
legacy = app.chains.create(dup_book, "Дубль", CHAT, 0.5)        # дубль, оставшийся от прежней версии
legacy.meta.update({"status": chains_mod.FAILED})
legacy.save()
__import__("time").sleep(1.1)                                   # номера цепочек — по времени создания
fresh_job = app.jobs.add("dup.epub", CHAT, dup_book)
fresh = chains_mod.pick_for(app.chains, dup_book, fresh_job.id, "Дубль", CHAT, 0.5)
check("новая нарезка книги заменяет прежние цепочки этой книги",
      fresh.id not in (old_chain.id, legacy.id)
      and app.chains.by_id(old_chain.id).status == chains_mod.REPLACED
      and app.chains.by_id(legacy.id).status == chains_mod.REPLACED)
card = page.chains_card()
check("на странице у книги одна плашка — текущая", card.count("Книга по частям: Дубль") == 1
      and fresh.id in card and old_chain.id not in card, card[:300])
stale = app.chains.create(dup_book, "Дубль", CHAT, 0.5)          # старый дубль без пометки «заменена»
stale.meta.update({"status": chains_mod.FAILED})
stale.save()
check("и дубли из прежних версий тоже не показываются: по одной плашке на книгу",
      page.chains_card().count("Книга по частям: Дубль") == 1)
for number in range(6):
    other = app.chains.create(make_epub(work / f"other{number}.epub", 3000), f"Другая {number}", CHAT, 0.5)
    other.meta.update({"status": chains_mod.DONE})
    other.save()
recent = app.chains.recent(5)
check("на странице — последние пять книг, готовые тоже, по одной плашке на книгу",
      len(recent) == 5 and len({c.meta["book"] for c in recent}) == 5
      and page.chains_card().count("Книга по частям") == 5)

# ── 11. «вся книга заново» после остановки ──────────────────────────────────
whole_book = make_epub(work / "whole.epub", 40000)
__import__("time").sleep(1.1)                                   # плашки — пять самых новых книг
page.restart_book = app.restart_book
stopped_parent = app.jobs.add("whole.epub", CHAT, whole_book)
old_whole = app.chains.create(whole_book, "Целиком", CHAT, 0.5)
old_whole.meta["job"] = stopped_parent.id
old_whole.set_parts([{"index": i, "total": 2, "title": f"Целиком — часть {i} из 2", "epub": str(whole_book),
                      "hours": 0.3} for i in (1, 2)])
stopped_parts = []
for part in old_whole.parts:
    item = app.jobs.add(part["title"], CHAT, whole_book)
    item.meta.update({"chain": old_whole.id, "part_index": part["index"], "status": "stopped",
                      "note": "остановлено вручную"})
    item.save()
    part["job_id"], part["status"] = item.id, "stopped"
    stopped_parts.append(item)
old_whole.meta["status"] = "stopped"
old_whole.save()
stopped_parent.meta.update({"status": "stopped", "chain": old_whole.id})
stopped_parent.save()
row = page.job_row(app.jobs.by_id(stopped_parts[1].id))
check("у остановленной части — и «повторить часть», и «вся книга заново»",
      "повторить часть" in row and f"/chain/restart/{old_whole.id}" in row, row[-400:])
check("на плашке книги — «вся книга заново»", f"/chain/restart/{old_whole.id}" in page.chains_card())
before = {job.id for job in app.jobs.load()}
page.route("POST", f"/chain/restart/{old_whole.id}")
fresh_jobs = [job for job in app.jobs.load() if job.id not in before]
fresh_chain = app.chains.by_id(fresh_jobs[0].meta.get("chain") or "") if fresh_jobs else None
check("книга начата заново: прежняя нарезка заменена, новая — с нуля, все части",
      app.chains.by_id(old_whole.id).status == chains_mod.REPLACED and fresh_chain is not None
      and fresh_chain.id != old_whole.id and len(fresh_chain.parts) == 2
      and all(part.get("status") != "done" for part in fresh_chain.parts),
      str([j.meta for j in fresh_jobs][:1]))
app.bot.sent = []
app.repeat_job(CHAT, stopped_parent.meta["session"])
check("«повторить» у самой книги по частям — тоже вся книга заново", said(app.bot.sent, "всю книгу заново"),
      str(app.bot.sent))

# ── 12. часть озвучена, упала сборка части — пересобрать здесь, без машины ──
botmod.DATA = work / "data"                                     # сырьё частей — во временном томе
glue_book_epub = make_epub(work / "gluefail.epub", 40000)
glue_parent = app.jobs.add("gluefail.epub", CHAT, glue_book_epub)
glue_chain = app.chains.create(glue_book_epub, "Сборка части", CHAT, 0.5)
glue_chain.meta["job"] = glue_parent.id
glue_chain.set_parts([{"index": 1, "total": 1, "title": "Сборка части — часть 1 из 1", "epub": str(glue_book_epub),
                       "hours": 0.3}])
glue_part = app.jobs.add("gluefail-part1.epub", CHAT, glue_book_epub)
glue_part.meta.update({"chain": glue_chain.id, "part_index": 1, "parts_total": 1, "status": "failed",
                       "note": "шаг «Часть 1: m4b и read-along» упал", "book": str(work / "gluefail-part1.epub")})
glue_part.save()
glue_part.log_line("сырьё части 1 распаковано: /data/parts/x/part-1\nОшибка: [Errno 18] Invalid cross-device link")
glue_chain.parts[0].update({"job_id": glue_part.id, "status": "failed"})
glue_chain.save()
glue_parent.meta.update({"status": "waiting", "chain": glue_chain.id})
glue_parent.save()
raw_dir = app.parts_dir(glue_chain) / "part-1"
raw_dir.mkdir(parents=True, exist_ok=True)
(raw_dir / "raw.flac").write_bytes(b"x")
local_runs = []
real_local = app.jobs.start_local
app.jobs.start_local = lambda job_obj, script, arguments: local_runs.append((job_obj.id, str(script), list(arguments)))
started_before = len(started)
app.bot.sent = []
app.chains_pass()
check("упала только сборка части — она пересобирается здесь из сырья, машина не нужна",
      local_runs and local_runs[-1][0] == glue_part.id and local_runs[-1][1].endswith("glue_book.py")
      and "--part" in local_runs[-1][2] and local_runs[-1][2][-1] == "gluefail-part1"
      and len(started) == started_before and said(app.bot.sent, "без машины"), str((local_runs, app.bot.sent)))
again_part = app.jobs.by_id(glue_part.id)
again_part.meta.update({"status": "failed"})
again_part.save()
chain_again = app.chains.by_id(glue_chain.id)
chain_again.parts[0]["status"] = "failed"
chain_again.save()
app.chains_pass()
check("пересборка не помогла — дальше обычный повтор части (один раз сами)",
      len(local_runs) == 1 and app.jobs.by_id(glue_part.id).status == "queued")
app.jobs.start_local = real_local

# ── 13. собранную книгу можно собрать заново (только звук) — и с выбранным стерео ──
import shutil as shutil_mod
app.jobs.start_local = lambda job_obj, script, arguments: local_runs.append((job_obj.id, str(script), list(arguments)))
app.settings.change(stereo="space", keep_raw_days=2)
local_runs.clear()
done_parent = app.jobs.add("done.epub", CHAT, glue_book_epub)
done_chain = app.chains.create(glue_book_epub, "Собранная книга", CHAT, 0.5)
done_chain.meta["job"] = done_parent.id
done_chain.set_parts([{"index": 1, "total": 1, "title": "Собранная книга — часть 1 из 1",
                       "epub": str(glue_book_epub), "hours": 0.3}])
done_chain.parts[0].update({"status": "done"})
done_chain.meta.update({"status": "done", "finished": time.time()})
done_chain.save()
raw_done = app.parts_dir(done_chain) / "part-1"
raw_done.mkdir(parents=True, exist_ok=True)
(raw_done / "raw.flac").write_bytes(b"x")
message = app.glue_chain(done_chain.id)
args = local_runs[-1][2] if local_runs else []
check("собранную книгу собирают заново без новой озвучки — с выбранным звуком",
      "Пересобираю" in message and args and args[args.index("--stereo") + 1] == "space"
      and local_runs[-1][1].endswith("glue_book.py"), str((message, args)))
check("и книга снова в сборке, а не «пересобирать нечего»",
      app.chains.by_id(done_chain.id).status == chains_mod.GLUING)

local_runs.clear()
gone_parent = app.jobs.add("gone.epub", CHAT, glue_book_epub)
gone_chain = app.chains.create(glue_book_epub, "Собранная и убранная", CHAT, 0.5)
gone_chain.meta["job"] = gone_parent.id
gone_chain.set_parts([{"index": 1, "total": 1, "title": "Собранная и убранная — часть 1 из 1",
                       "epub": str(glue_book_epub), "hours": 0.3}])
gone_chain.parts[0].update({"status": "done"})
gone_chain.meta.update({"status": "done", "finished": time.time()})
gone_chain.save()
message = app.glue_chain(gone_chain.id)
check("сырьё уже убрано — честно сказано, что заново только новой озвучкой",
      "сырьё убрано" in message and not local_runs, str((message, local_runs)))

# Страница: у собранной книги есть кнопка «собрать заново (только звук)».
page = webmod.WebApp(app.jobs, launch=app.launch, settings=app.settings, chains=app.chains,
                     continue_chain=app.continue_chain, glue=app.glue_chain, ask_split=app.ask_split)
shown_epub = make_epub(work / "shown.epub", 40000)     # своя книга: одна плашка на книгу
shown_parent = app.jobs.add("shown.epub", CHAT, shown_epub)
shown_chain = app.chains.create(shown_epub, "Показанная собранная", CHAT, 0.5)
shown_chain.meta["job"] = shown_parent.id
shown_chain.set_parts([{"index": 1, "total": 1, "title": "Показанная собранная — часть 1 из 1",
                        "epub": str(shown_epub), "hours": 0.3}])
shown_chain.parts[0].update({"status": "done"})
archive = work / "Показанная собранная.zip"
archive.write_bytes(b"PK" + b"0" * 2048)
shown_parent.meta["result"] = str(archive)
shown_parent.save()
shown_chain.meta.update({"status": "done", "finished": time.time(), "final_job": shown_parent.id})
shown_chain.save()
body = page.chains_card()
check("на странице у собранной книги — «собрать заново (только звук)»",
      "собрать заново (только звук)" in body and f"/chain/final/{shown_chain.id}" in body)
check("и ссылка на собранную книгу — прямо в плашке книги, с размером",
      "Книга собрана:" in body and "Показанная собранная.zip" in body and "КБ" in body,
      body[body.find("Книга собрана:"):][:160] if "Книга собрана:" in body else "нет строки")

bad = [name for name, ok in results if not ok]
print(f"  (проверок: {len(results)})")
sys.exit(1 if bad else 0)
