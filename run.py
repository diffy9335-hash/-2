import os, sqlite3, asyncio, re
from datetime import datetime, timezone
from contextlib import contextmanager
from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart, Command
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter, TelegramAPIError
from dotenv import load_dotenv
load_dotenv()
TOKEN=os.getenv('BOT_TOKEN',''); ADMINS={int(x) for x in os.getenv('ADMIN_IDS','').split(',') if x.strip()}; DB=os.getenv('DB_PATH','game.db')
dp=Dispatcher(); pending={}
@contextmanager
def db():
    c=sqlite3.connect(DB,timeout=10); c.row_factory=sqlite3.Row
    try:
        with c: yield c
    finally: c.close()
def init():
    with db() as c:
        c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,name TEXT,points INTEGER DEFAULT 0); CREATE TABLE IF NOT EXISTS matches(id INTEGER PRIMARY KEY,home TEXT,away TEXT,result TEXT); CREATE TABLE IF NOT EXISTS predictions(uid INTEGER,mid INTEGER,pick TEXT,PRIMARY KEY(uid,mid)); CREATE TABLE IF NOT EXISTS leagues(id INTEGER PRIMARY KEY,name TEXT UNIQUE); CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT); CREATE TABLE IF NOT EXISTS promos(code TEXT PRIMARY KEY,points INTEGER,lim INTEGER); CREATE TABLE IF NOT EXISTS redeemed(code TEXT,uid INTEGER,PRIMARY KEY(code,uid));''')
        for table,col,typ in [('users','blocked','INTEGER DEFAULT 0'),('users','notify','INTEGER DEFAULT 1'),('matches','league','INTEGER'),('matches','kickoff','TEXT'),('matches','score','TEXT'),('matches','cancelled','INTEGER DEFAULT 0')]:
            if col not in [r[1] for r in c.execute(f'PRAGMA table_info({table})')]: c.execute(f'ALTER TABLE {table} ADD COLUMN {col} {typ}')
        c.executescript("""CREATE TABLE IF NOT EXISTS coupons(id INTEGER PRIMARY KEY,uid INTEGER,status TEXT DEFAULT 'pending'); CREATE TABLE IF NOT EXISTS legs(cid INTEGER,mid INTEGER,pick TEXT,PRIMARY KEY(cid,mid)); CREATE TABLE IF NOT EXISTS drafts(uid INTEGER,mid INTEGER,pick TEXT,PRIMARY KEY(uid,mid)); CREATE TABLE IF NOT EXISTS daily(uid INTEGER,day TEXT,PRIMARY KEY(uid,day));""")
        c.execute('INSERT OR IGNORE INTO settings VALUES(?,?)',('maintenance','0'))
init()
def now(): return datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M')
def kb(rows): return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=str(t)[:64],callback_data=v) for t,v in row] for row in rows])
def register(u):
    with db() as c: c.execute('INSERT INTO users(id,name) VALUES(?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name',(u.id,u.full_name))
def allowed(uid):
    if uid in ADMINS:return True
    with db() as c:return not c.execute('SELECT blocked FROM users WHERE id=?',(uid,)).fetchone()[0] and c.execute("SELECT value FROM settings WHERE key='maintenance'").fetchone()[0]=='0'
def menu(uid):
    rows=[[('⚽ Матчи','matches'),('🏆 Турниры','leagues')],[('👤 Профиль','profile'),('📊 Рейтинг','top')],[('📋 Мои прогнозы','mine'),('📅 Расписание','schedule')],[('📊 Результаты','results'),('🎟 Промокод','promo')],[('⚙ Настройки','settings'),('🎁 Бонус','daily')],[('📋 Экспресс','coupon')]]
    if uid in ADMINS:rows.append([('🛠 Админ-панель','admin')])
    return rows
def settle(c):
    for r in c.execute("SELECT id,uid FROM coupons WHERE status='pending'").fetchall():
        legs=c.execute('SELECT l.pick,m.result,m.cancelled FROM legs l JOIN matches m ON m.id=l.mid WHERE l.cid=?',(r['id'],)).fetchall()
        if any(x['cancelled'] for x in legs): status='cancelled'
        elif any(x['result'] is None for x in legs): continue
        else: status='won' if all(x['pick']==x['result'] for x in legs) else 'lost'
        c.execute('UPDATE coupons SET status=? WHERE id=?',(status,r['id']))
        if status=='won': c.execute('UPDATE users SET points=points+? WHERE id=?',(100*len(legs),r['uid']))
def finish(mid,h,a):
    result='1' if h>a else '2' if a>h else 'X'
    with db() as c:
        c.execute('BEGIN IMMEDIATE'); r=c.execute('UPDATE matches SET result=?,score=? WHERE id=? AND result IS NULL AND cancelled=0',(result,f'{h}:{a}',mid))
        if not r.rowcount:return None
        c.execute('UPDATE users SET points=points+100 WHERE id IN (SELECT uid FROM predictions WHERE mid=? AND pick=?)',(mid,result)); settle(c); return [(r['uid'],r['pick']==result) for r in c.execute('SELECT p.uid,p.pick FROM predictions p JOIN users u ON u.id=p.uid WHERE mid=? AND u.notify=1 AND u.blocked=0',(mid,))]
async def send_many(bot,items):
    good=bad=0
    for uid,msg in items:
        try:
            try: await bot.send_message(uid,msg)
            except TelegramRetryAfter as e:
                await asyncio.sleep(e.retry_after+1); await bot.send_message(uid,msg)
            good+=1
        except TelegramAPIError:bad+=1
        await asyncio.sleep(.06)
    return good,bad
@dp.message(CommandStart())
async def start(m):
    register(m.from_user); uid=m.from_user.id; pending.pop(uid,None)
    await m.answer('⚽️ FOOTBALL PREDICT\n\nВиртуальные ставки на футбол. Монеты, одиночные прогнозы и экспрессы.',reply_markup=kb(menu(uid))) if allowed(uid) else await m.answer('Доступ временно ограничен.')
@dp.callback_query()
async def callback(q):
    register(q.from_user); uid=q.from_user.id; a=q.data or ''; pending.pop(uid,None)
    if not allowed(uid):await q.answer('Доступ ограничен',show_alert=True);return
    if a.startswith('a:') and uid not in ADMINS:await q.answer('Нет доступа');return
    rows=[]; msg=''; back='home'
    with db() as c:
        if a=='home':msg='⚽ FOOTBALL PREDICT';rows=menu(uid)
        elif a=='profile':
            u=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone(); n,d,w=c.execute('SELECT COUNT(*),COUNT(m.result),COALESCE(SUM(p.pick=m.result),0) FROM predictions p JOIN matches m ON m.id=p.mid WHERE uid=? AND m.cancelled=0',(uid,)).fetchone();msg=f'👤 {u["name"]}\nМонеты: {u["points"]}\nПрогнозы: {n}\nВерные: {w}\nНеверные: {d-w}\nТочность: {100*w/d if d else 0:.1f}%'
        elif a=='daily':
            c.execute('BEGIN IMMEDIATE'); day=now()[:10]
            if c.execute('INSERT OR IGNORE INTO daily VALUES(?,?)',(uid,day)).rowcount:
                c.execute('UPDATE users SET points=points+50 WHERE id=?',(uid,));msg='🎁 Получено 50 монет.'
            else:msg='Бонус сегодня уже получен (UTC).'
        elif a=='coupon':
            msg='📋 Экспресс-прогноз (бесплатный)';legs=c.execute('SELECT d.*,m.home,m.away FROM drafts d JOIN matches m ON m.id=d.mid WHERE d.uid=?',(uid,)).fetchall()
            for x in legs:msg+=f'\n{x["home"]} — {x["away"]}: {x["pick"]}';rows.append([('Удалить '+str(x['mid']),f'cd:{x["mid"]}')])
            rows.extend([[('Добавить событие','matches')],[('Подтвердить экспресс','cs'),('Очистить','cc')],[('История экспрессов','ch')]])
        elif a.startswith('e:'):
            _,mid,pick=a.split(':');c.execute('BEGIN IMMEDIATE');m=c.execute('SELECT id FROM matches WHERE id=? AND result IS NULL AND cancelled=0 AND (kickoff IS NULL OR kickoff>?)',(mid,now())).fetchone();msg='Матч закрыт.'
            if m and pick in ('1','X','2'):
                if c.execute('SELECT COUNT(*) FROM drafts WHERE uid=? AND mid<>?',(uid,mid)).fetchone()[0]>=10:msg='Максимум 10 событий.'
                else:c.execute('INSERT INTO drafts VALUES(?,?,?) ON CONFLICT(uid,mid) DO UPDATE SET pick=excluded.pick',(uid,mid,pick));msg='Событие добавлено.'
            rows=[[('Купон','coupon'),('Другой матч','matches')]]
        elif a.startswith('cd:') or a=='cc':
            if a=='cc':c.execute('DELETE FROM drafts WHERE uid=?',(uid,))
            else:c.execute('DELETE FROM drafts WHERE uid=? AND mid=?',(uid,a[3:]))
            msg='Купон обновлён.';back='coupon'
        elif a=='cs':
            c.execute('BEGIN IMMEDIATE');legs=c.execute('SELECT d.*,m.result,m.cancelled,m.kickoff FROM drafts d JOIN matches m ON m.id=d.mid WHERE d.uid=?',(uid,)).fetchall()
            msg='Нужно 2–10 открытых событий.'
            if 2<=len(legs)<=10 and all(x['result'] is None and not x['cancelled'] and (not x['kickoff'] or x['kickoff']>now()) for x in legs):
                cid=c.execute('INSERT INTO coupons(uid) VALUES(?)',(uid,)).lastrowid;c.executemany('INSERT INTO legs VALUES(?,?,?)',[(cid,x['mid'],x['pick']) for x in legs]);c.execute('DELETE FROM drafts WHERE uid=?',(uid,));msg=f'✅ Экспресс #{cid} принят.'
            back='coupon'
        elif a=='ch':
            msg='История экспрессов';labels={'pending':'Ожидание','won':'Верно','lost':'Неверно','cancelled':'Отменён'}
            for x in c.execute('SELECT * FROM coupons WHERE uid=? ORDER BY id DESC LIMIT 10',(uid,)):
                msg+=f'\n#{x["id"]} · {labels[x["status"]]}'
                for y in c.execute('SELECT l.pick,m.home,m.away FROM legs l JOIN matches m ON m.id=l.mid WHERE cid=?',(x['id'],)):msg+=f'\n  {y["home"]} — {y["away"]}: {y["pick"]}'
            back='coupon'
        elif a in ('matches','schedule','results','mine') or a.startswith('l:'):
            sql='SELECT m.*,l.name AS league_name FROM matches m LEFT JOIN leagues l ON l.id=m.league WHERE m.cancelled=0'; args=[]
            if a=='matches' or a.startswith('l:'):sql+=' AND m.result IS NULL AND (m.kickoff IS NULL OR m.kickoff>?)';args.append(now())
            if a.startswith('l:'):sql+=' AND m.league=?';args.append(int(a[2:]))
            if a=='results':sql+=' AND m.result IS NOT NULL'
            if a=='schedule':sql+=' AND m.result IS NULL'
            if a=='mine':sql+=' AND EXISTS(SELECT 1 FROM predictions p WHERE p.mid=m.id AND p.uid=?)';args.append(uid)
            ms=c.execute(sql+' ORDER BY m.kickoff IS NULL,m.kickoff,m.id DESC LIMIT 20',args).fetchall();msg={'matches':'⚽ Матчи','schedule':'📅 Расписание (UTC)','results':'📊 Результаты','mine':'📋 Мои прогнозы'}.get(a,'🏆 Матчи турнира')
            if not ms:msg+='\nПока пусто.'
            for m in ms:
                label=f'{m["home"]} — {m["away"]}'
                if a=='mine':
                    p=c.execute('SELECT pick FROM predictions WHERE uid=? AND mid=?',(uid,m['id'])).fetchone()[0];msg+=f'\n{label}: {p} · '+('ожидание' if m['result'] is None else 'верно' if p==m['result'] else 'неверно')
                elif a in ('schedule','results'):msg+=f'\n{label} | '+str(m['score'] or m['result'] or m['kickoff'] or 'без даты')
                else:rows.append([(label,f'm:{m["id"]}')])
        elif a=='leagues':
            msg='🏆 Турниры';rows=[[(r['name'],f'l:{r["id"]}')] for r in c.execute('SELECT * FROM leagues ORDER BY id DESC LIMIT 30')]
        elif a.startswith('m:'):
            mid=int(a[2:]); m=c.execute('SELECT * FROM matches WHERE id=? AND result IS NULL AND cancelled=0 AND (kickoff IS NULL OR kickoff>?)',(mid,now())).fetchone();msg='Матч закрыт.'
            if m:msg=f'{m["home"]} — {m["away"]}\nВыбери исход. Верный прогноз: +100 монет.';rows=[[('П1',f'p:{mid}:1'),('Х',f'p:{mid}:X'),('П2',f'p:{mid}:2')],[('Экспресс П1',f'e:{mid}:1'),('Экспресс Х',f'e:{mid}:X'),('Экспресс П2',f'e:{mid}:2')]]
        elif a.startswith('p:'):
            _,mid,pick=a.split(':');c.execute('BEGIN IMMEDIATE');m=c.execute('SELECT id FROM matches WHERE id=? AND result IS NULL AND cancelled=0 AND (kickoff IS NULL OR kickoff>?)',(mid,now())).fetchone();msg='Матч закрыт.'
            if m and pick in ('1','X','2'):msg='✅ Прогноз принят!' if c.execute('INSERT OR IGNORE INTO predictions VALUES(?,?,?)',(uid,mid,pick)).rowcount else 'Прогноз уже сделан.'
        elif a=='top':msg='🏆 Топ-10\n'+'\n'.join(f'{i}. {r["name"]} — {r["points"]}' for i,r in enumerate(c.execute('SELECT * FROM users WHERE blocked=0 ORDER BY points DESC,id LIMIT 10'),1))
        elif a=='settings':
            enabled=c.execute('SELECT notify FROM users WHERE id=?',(uid,)).fetchone()[0];msg='⚙ Настройки';rows=[[('Уведомления: '+('вкл' if enabled else 'выкл'),'notify')]]
        elif a=='notify':c.execute('UPDATE users SET notify=1-notify WHERE id=?',(uid,));msg='Настройка изменена.';back='settings'
        elif a=='promo':pending[uid]=('promo',);msg='Введи промокод.'
        elif a=='admin' and uid in ADMINS:
            msg='🛠 Админ-панель';rows=[[('Создать матч','a:add'),('Матчи','a:list')],[('Создать турнир','a:league'),('Турниры','a:leagues')],[('Пользователь','a:user'),('Промокоды','a:promos')],[('Рассылка','a:broadcast'),('Статистика','a:stats')],[('Техработы','a:maintenance')]]
        elif a.startswith('a:'):
            back='admin';parts=a.split(':');act=parts[1]
            prompts={'add':'Хозяева | Гости | ID турнира (0 без турнира) | ГГГГ-ММ-ДД ЧЧ:ММ (UTC)','league':'Название турнира','user':'Telegram ID пользователя','broadcast':'Текст рассылки (до 3500 символов)','newpromo':'КОД | монеты | лимит активаций','edit':'Хозяева | Гости | ID турнира (0 без турнира) | ГГГГ-ММ-ДД ЧЧ:ММ (UTC)','finish':'Счёт в формате 2:1','points':'Новый баланс монет (целое неотрицательное число)'}
            if act in prompts:pending[uid]=tuple(parts[1:]);msg=prompts[act]
            elif act=='list':msg='Управление матчами';rows=[[(f'#{r["id"]} {r["home"]} — {r["away"]}',f'a:match:{r["id"]}')] for r in c.execute('SELECT * FROM matches WHERE result IS NULL AND cancelled=0 ORDER BY id DESC LIMIT 30')]
            elif act=='match':
                mid=int(parts[2]);msg=f'Матч #{mid}';rows=[[('Редактировать',f'a:edit:{mid}'),('Результат',f'a:finish:{mid}')],[('Отменить матч',f'a:cancelask:{mid}')]]
            elif act=='cancelask':msg='Отменить матч? Прогнозы не будут учитываться.';rows=[[('Подтвердить',f'a:cancel:{parts[2]}')]]
            elif act=='cancel':msg='Матч отменён.' if c.execute('UPDATE matches SET cancelled=1 WHERE id=? AND result IS NULL AND cancelled=0',(parts[2],)).rowcount else 'Матч уже закрыт.';settle(c)
            elif act=='leagues':msg='Турниры\n'+'\n'.join(f'#{r["id"]} {r["name"]}' for r in c.execute('SELECT * FROM leagues LIMIT 30'))
            elif act=='promos':msg='Промокоды\n'+'\n'.join(f'{r["code"]} · {r["points"]} монет · лимит {r["lim"]}' for r in c.execute('SELECT * FROM promos LIMIT 20'));rows=[[('Создать','a:newpromo')]]
            elif act=='stats':msg='📊 Статистика\n'+'\n'.join(f'{label}: {c.execute(sql).fetchone()[0]}' for label,sql in [('Пользователи','SELECT COUNT(*) FROM users'),('Матчи','SELECT COUNT(*) FROM matches'),('Прогнозы','SELECT COUNT(*) FROM predictions'),('Завершённые матчи','SELECT COUNT(*) FROM matches WHERE result IS NOT NULL')])
            elif act=='maintenance':c.execute("UPDATE settings SET value=CASE value WHEN '0' THEN '1' ELSE '0' END WHERE key='maintenance'");msg='Техработы: '+('включены' if c.execute("SELECT value FROM settings WHERE key='maintenance'").fetchone()[0]=='1' else 'выключены')
            elif act=='block':c.execute('UPDATE users SET blocked=1-blocked WHERE id=?',(parts[2],));msg='Статус изменён.'
            else:msg='Действие недоступно.'
        else:msg='Действие недоступно.'
    if a!='home':rows.append([('⬅ Назад',back)])
    await q.answer()
    try:await q.message.edit_text(msg[:4000],reply_markup=kb(rows))
    except TelegramBadRequest as e:
        if 'message is not modified' not in str(e):raise
@dp.message(Command('cancel'))
async def cancel(m):pending.pop(m.from_user.id,None);await start(m)
@dp.message(F.text)
async def input_text(m):
    register(m.from_user);uid=m.from_user.id;s=pending.get(uid)
    if not allowed(uid):await m.answer('Доступ ограничен.');return
    if not s:await m.answer('Выбери действие в меню.',reply_markup=kb(menu(uid)));return
    act=s[0];t=m.text.strip();rows=[];notice=None
    if act!='promo' and uid not in ADMINS:return
    try:
        with db() as c:
            if act in ('add','edit'):
                h,a,l,k=map(str.strip,t.split('|'));l=int(l);k=datetime.strptime(k,'%Y-%m-%d %H:%M').strftime('%Y-%m-%d %H:%M');assert 0<len(h)<=50 and 0<len(a)<=50 and h!=a and k>now();assert l==0 or c.execute('SELECT id FROM leagues WHERE id=?',(l,)).fetchone()
                if act=='add':mid=c.execute('INSERT INTO matches(home,away,league,kickoff) VALUES(?,?,?,?)',(h,a,l or None,k)).lastrowid;msg=f'Матч #{mid} создан.'
                else:msg='Матч изменён.' if c.execute('UPDATE matches SET home=?,away=?,league=?,kickoff=? WHERE id=? AND result IS NULL AND cancelled=0 AND NOT EXISTS(SELECT 1 FROM predictions WHERE mid=?) AND NOT EXISTS(SELECT 1 FROM legs WHERE mid=matches.id)',(h,a,l or None,k,s[1],s[1])).rowcount else 'Нельзя менять матч с прогнозами или закрытый матч.'
            elif act=='league':assert 0<len(t)<=60;c.execute('INSERT INTO leagues(name) VALUES(?)',(t,));msg='Турнир создан.'
            elif act=='finish':h,a=map(int,t.split(':'));assert 0<=h<=99 and 0<=a<=99;notice=(int(s[1]),h,a);msg='Результат обработан.'
            elif act=='user':v=int(t);u=c.execute('SELECT * FROM users WHERE id=?',(v,)).fetchone();assert u;msg=f'{u["name"]}\nID: {v}\nМонеты: {u["points"]}\nБлокировка: {bool(u["blocked"])}';rows=[[('Изменить монеты',f'a:points:{v}'),('Блокировать / разблокировать',f'a:block:{v}')]]
            elif act=='points':v=int(t);assert 0<=v<=1000000000;c.execute('UPDATE users SET points=? WHERE id=?',(v,s[1]));msg='Монеты обновлены.'
            elif act=='newpromo':code,p,l=map(str.strip,t.split('|'));p,l=int(p),int(l);assert re.fullmatch(r'[A-Za-z0-9_-]{1,32}',code) and 0<p<=10000 and 0<l<=100000;c.execute('INSERT INTO promos VALUES(?,?,?)',(code.upper(),p,l));msg='Промокод создан.'
            elif act=='promo':
                c.execute('BEGIN IMMEDIATE');code=t.upper();p=c.execute('SELECT * FROM promos WHERE code=?',(code,)).fetchone();assert p and c.execute('SELECT COUNT(*) FROM redeemed WHERE code=?',(code,)).fetchone()[0]<p['lim'];c.execute('INSERT INTO redeemed VALUES(?,?)',(code,uid));c.execute('UPDATE users SET points=points+? WHERE id=?',(p['points'],uid));msg=f'Начислено {p["points"]} монет.'
            elif act=='broadcast':assert 0<len(t)<=3500;pending[uid]=('confirmbroadcast',t);await m.answer('Подтвердить рассылку? Напиши ДА или /cancel.');return
            elif act=='confirmbroadcast':assert t.upper()=='ДА';targets=[(r[0],s[1]) for r in c.execute('SELECT id FROM users WHERE blocked=0 AND notify=1')];msg='Рассылка завершена.'
            else:return
        pending.pop(uid,None)
        if notice:
            mid,h,a=notice;users=finish(mid,h,a)
            if users is None:msg='Матч уже закрыт или отменён.'
            else:
                good,bad=await send_many(m.bot,[(u,f'Матч #{mid}: {h}:{a}. '+('Верный прогноз: +100 монет!' if won else 'Прогноз не совпал.')) for u,won in users]);msg=f'Результат сохранён. Уведомления: {good}, ошибок: {bad}.'
        if act=='confirmbroadcast':good,bad=await send_many(m.bot,targets);msg=f'Рассылка: доставлено {good}, ошибок {bad}.'
        rows.append([('⬅ Назад','admin' if uid in ADMINS and act!='promo' else 'home')]);await m.answer(msg,reply_markup=kb(rows))
    except (ValueError,AssertionError,sqlite3.IntegrityError,OverflowError):await m.answer('Некорректные данные или действие невозможно. Повтори ввод либо /cancel.')
async def main():
    if not TOKEN:raise RuntimeError('Укажите BOT_TOKEN в .env')
    async with Bot(TOKEN) as bot:await dp.start_polling(bot)
if __name__=='__main__':asyncio.run(main())
