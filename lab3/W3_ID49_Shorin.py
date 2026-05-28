import sqlite3
import json
import logging
import pandas as pd
from urllib.parse import urlparse
from collections import Counter
from rapidfuzz import fuzz

def setup_logging(log_file='w3_project.log'):
    logger = logging.getLogger('w3')
    logger.setLevel(logging.DEBUG)
    logger.handlers.clear()

    fmt = logging.Formatter('%(asctime)s | %(levelname)-8s | %(message)s',
                            datefmt='%Y-%m-%d %H:%M:%S')

    # Консоль: INFO+
    ch = logging.StreamHandler()
    ch.setLevel(logging.INFO)
    ch.setFormatter(fmt)
    logger.addHandler(ch)

    # Файл: DEBUG+
    fh = logging.FileHandler(log_file, mode='w', encoding='utf-8')
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(fmt)
    logger.addHandler(fh)

    return logger


log = setup_logging()
log.info("Старт скрипта. Логирование настроено.")


DB_PATH = 'w3_database.sqlite'
CSV_PATH = 'coins_latest.csv'
CMC_LATEST_PATH = 'cmc_latest.json'
PRICE_TOLERANCE = 0.01  # 1% — порог "близости цен" для exact
FUZZY_PRICE_TOLERANCE = 0.05  # 5% — для fuzzy
FUZZY_TICKER_THRESHOLD = 80  # минимальный score (0..100) для fuzzy match

conn = sqlite3.connect(DB_PATH)
cur = conn.cursor()

# Добавим служебные поля, если их нет
def add_column_if_missing(table, col, ctype):
    cur.execute(f"PRAGMA table_info({table})")
    cols = [r[1] for r in cur.fetchall()]
    if col not in cols:
        cur.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ctype}")
        log.debug(f"Добавлена колонка {table}.{col} ({ctype})")


add_column_if_missing('coins', 'match_method', 'TEXT')
add_column_if_missing('coins', 'match_details', 'TEXT')
conn.commit()

# Цены из CSV
prices_df = pd.read_csv(CSV_PATH)
prices_map = dict(zip(prices_df['id'], prices_df['price'])) \
    if 'price' in prices_df.columns else {}
log.info(f"Загружено цен из CSV: {len(prices_map)}")

# CMC latest
with open(CMC_LATEST_PATH, 'r', encoding='utf-8') as f:
    cmc_latest = json.load(f)
cmc_listings = cmc_latest.get('data', cmc_latest) if isinstance(cmc_latest, dict) else cmc_latest
log.info(f"Загружено монет из cmc_latest.json: {len(cmc_listings)}")

# Текущие монеты coins
coins = pd.read_sql("SELECT * FROM coins", conn)
log.info(f"Монет в таблице coins на старте: {len(coins)}")

initial_coins_count = len(coins)

log.info("=== Задание 1: точное сопоставление ===")

# Группируем CMC по symbol
cmc_by_symbol = {}
for c in cmc_listings:
    sym = c.get('symbol', '').upper()
    cmc_by_symbol.setdefault(sym, []).append(c)

used_cmc_ids = set()  # для отслеживания, какие CMC ID уже использованы
exact_count = 0

# Уже сопоставленные монеты в БД (если запускаем повторно)
cur.execute("SELECT cmc_id FROM coins WHERE cmc_id IS NOT NULL")
for (cid,) in cur.fetchall():
    used_cmc_ids.add(cid)

for _, row in coins.iterrows():
    if pd.notna(row.get('cmc_id')):
        continue
    sym = (row['symbol'] or '').upper()
    coin_price = prices_map.get(row['id'])
    candidates = cmc_by_symbol.get(sym, [])
    if not candidates or coin_price is None:
        continue

    # Ищем кандидата с ценой в пределах порога
    best = None
    best_diff = None
    for cand in candidates:
        if cand['id'] in used_cmc_ids:
            continue
        cmc_price = cand.get('quote', {}).get('USD', {}).get('price')
        if cmc_price is None or cmc_price == 0:
            continue
        diff = abs(coin_price - cmc_price) / cmc_price
        log.debug(f"Сравнение цен: {sym} coins={coin_price}, CMC={cmc_price}, разница={diff:.4%}")
        if diff <= PRICE_TOLERANCE and (best_diff is None or diff < best_diff):
            best = cand
            best_diff = diff

    if best:
        cur.execute(
            "UPDATE coins SET cmc_id=?, match_method=?, match_details=? WHERE id=?",
            (best['id'], 'exact', f"price_diff={best_diff:.4%}", row['id'])
        )
        used_cmc_ids.add(best['id'])
        exact_count += 1

conn.commit()
log.info(f"Задание 1 завершено: точно сопоставлено {exact_count} монет")

log.info("=== Задание 2: нечёткое сопоставление ===")

coins = pd.read_sql("SELECT * FROM coins", conn)
unmatched = coins[coins['cmc_id'].isna()]
fuzzy_count = 0

# Подготовим список несопоставленных CMC с их ценами
unmatched_cmc = [c for c in cmc_listings if c['id'] not in used_cmc_ids]

for _, row in unmatched.iterrows():
    coin_price = prices_map.get(row['id'])
    if coin_price is None:
        continue
    sym = (row['symbol'] or '').upper()

    # 1) Кандидаты по близости цены
    price_candidates = []
    for cand in unmatched_cmc:
        if cand['id'] in used_cmc_ids:
            continue
        cmc_price = cand.get('quote', {}).get('USD', {}).get('price')
        if cmc_price is None or cmc_price == 0:
            continue
        diff = abs(coin_price - cmc_price) / cmc_price
        if diff <= FUZZY_PRICE_TOLERANCE:
            price_candidates.append((cand, diff))

    if not price_candidates:
        continue

    # 2) Среди ценовых кандидатов ищем похожий тикер
    best = None
    best_score = 0
    best_diff = None
    for cand, diff in price_candidates:
        score = fuzz.ratio(sym, cand.get('symbol', '').upper())
        if score >= FUZZY_TICKER_THRESHOLD and score > best_score:
            best, best_score, best_diff = cand, score, diff

    if best:
        log.warning(
            f"Fuzzy: coins.symbol={sym} -> CMC.symbol={best['symbol']}, "
            f"score={best_score}, price_diff={best_diff:.4%}"
        )
        cur.execute(
            "UPDATE coins SET cmc_id=?, match_method=?, match_details=? WHERE id=?",
            (best['id'], 'fuzzy',
             f"ticker_score={best_score};price_diff={best_diff:.4%}",
             row['id'])
        )
        used_cmc_ids.add(best['id'])
        fuzzy_count += 1

conn.commit()
log.info(f"Задание 2 завершено: нечётко сопоставлено {fuzzy_count} монет")

log.info("=== Задание 3: наивное сопоставление + добавление из cmc_map ===")

# В реальном проекте здесь был бы запрос к API /v1/cryptocurrency/map
# Здесь подразумеваем, что данные есть в файле cmc_map.json (если есть)
try:
    with open('cmc_map.json', 'r', encoding='utf-8') as f:
        cmc_map_data = json.load(f)
    cmc_map = cmc_map_data.get('data', cmc_map_data) if isinstance(cmc_map_data, dict) else cmc_map_data
    log.info(f"Загружен cmc_map: {len(cmc_map)} монет")
except FileNotFoundError:
    log.error("Файл cmc_map.json не найден, задание 3 пропущено")
    cmc_map = []

naive_count = 0
added_count = 0

if cmc_map:
    # Группируем map по symbol
    map_by_symbol = {}
    for m in cmc_map:
        map_by_symbol.setdefault(m['symbol'].upper(), []).append(m)

    # Наивное сопоставление: первый подходящий по symbol
    coins = pd.read_sql("SELECT * FROM coins", conn)
    unmatched = coins[coins['cmc_id'].isna()]
    for _, row in unmatched.iterrows():
        sym = (row['symbol'] or '').upper()
        for cand in map_by_symbol.get(sym, []):
            if cand['id'] in used_cmc_ids:
                continue
            cur.execute(
                "UPDATE coins SET cmc_id=?, match_method=?, match_details=? WHERE id=?",
                (cand['id'], 'naive', 'first_symbol_match', row['id'])
            )
            used_cmc_ids.add(cand['id'])
            naive_count += 1
            log.debug(f"Naive: {sym} -> CMC id={cand['id']}")
            break

    # Добавляем новые монеты (не inactive и не сопоставленные)
    for m in cmc_map:
        if m.get('status') == 'inactive' and m.get('is_active') == 0:
            continue
        # Различные варианты поля статуса
        status = m.get('status', 'active')
        if status == 'inactive':
            continue
        if m['id'] in used_cmc_ids:
            continue
        cur.execute(
            "INSERT INTO coins (name, symbol, cmc_id, match_method, match_details) "
            "VALUES (?, ?, ?, ?, ?)",
            (m.get('name'), m.get('symbol'), m['id'], 'added_from_map', None)
        )
        used_cmc_ids.add(m['id'])
        added_count += 1

    conn.commit()

log.info(f"Задание 3: наивно сопоставлено {naive_count}, добавлено новых {added_count}")

log.info("=== Задания 4-5: загрузка info из cmc_info ===")

# В реальной задаче — запрос к /v2/cryptocurrency/info батчами по cmc_id
# Здесь предполагаем наличие файла cmc_info.json (кэш ответов API)
try:
    with open('cmc_info.json', 'r', encoding='utf-8') as f:
        cmc_info_raw = json.load(f)
    cmc_info = cmc_info_raw.get('data', cmc_info_raw)
    log.info(f"Загружен cmc_info для {len(cmc_info)} монет")
except FileNotFoundError:
    log.error("cmc_info.json не найден, задания 4-6 пропущены")
    cmc_info = {}

REQUIRED_SOCIAL_TYPES = ['website', 'whitepaper', 'github', 'twitter']


def extract_socials_required(info):
    """Извлекает обязательные socials в формате [{type,link},...]."""
    urls = info.get('urls', {})
    result = []
    # website -> urls['website']
    for link in urls.get('website', []) or []:
        result.append({'type': 'website', 'link': link})
    # whitepaper -> urls['technical_doc']
    for link in urls.get('technical_doc', []) or []:
        result.append({'type': 'whitepaper', 'link': link})
    # github -> urls['source_code']
    for link in urls.get('source_code', []) or []:
        result.append({'type': 'github', 'link': link})
    # twitter -> urls['twitter']
    for link in urls.get('twitter', []) or []:
        result.append({'type': 'twitter', 'link': link})
    return result


coins = pd.read_sql("SELECT id, cmc_id FROM coins WHERE cmc_id IS NOT NULL", conn)
task4_count = 0
task5_count = 0

for _, row in coins.iterrows():
    cmc_id_str = str(int(row['cmc_id']))
    info = cmc_info.get(cmc_id_str)
    if info is None:
        log.debug(f"Нет info для cmc_id={cmc_id_str}")
        continue

    # Задание 4: name + explorers
    name = info.get('name')
    explorers = (info.get('urls') or {}).get('explorer', []) or []
    explorers_json = json.dumps(explorers, ensure_ascii=False)
    cur.execute(
        "UPDATE coins SET name=?, explorers=? WHERE id=?",
        (name, explorers_json, row['id'])
    )
    task4_count += 1

    # Задание 5: socials
    socials = extract_socials_required(info)
    cur.execute(
        "UPDATE coins SET socials=? WHERE id=?",
        (json.dumps(socials, ensure_ascii=False), row['id'])
    )
    task5_count += 1

conn.commit()
log.info(f"Задание 4: обновлено {task4_count} монет (name, explorers)")
log.info(f"Задание 5: обновлено {task5_count} монет (обязательные socials)")

log.info("=== Задание 6: анализ дополнительных socials, топ-5 ===")

# Карта домен -> тип
DOMAIN_TO_TYPE = {
    't.me': 'telegram', 'telegram.org': 'telegram', 'telegram.me': 'telegram',
    'discord.gg': 'discord', 'discord.com': 'discord',
    'medium.com': 'medium',
    'reddit.com': 'reddit',
    'facebook.com': 'facebook', 'fb.com': 'facebook',
    'youtube.com': 'youtube', 'youtu.be': 'youtube',
    'instagram.com': 'instagram',
    'linkedin.com': 'linkedin',
    'tiktok.com': 'tiktok',
    'bitcointalk.org': 'bitcointalk',
    'slack.com': 'slack',
    'gitter.im': 'gitter',
}


def classify_url(url):
    try:
        host = urlparse(url).netloc.lower().lstrip('www.')
    except Exception:
        return None
    for dom, t in DOMAIN_TO_TYPE.items():
        if dom in host:
            return t
    return None


# Поля urls в cmc_info, не входящие в обязательные
EXTRA_URL_FIELDS = ['chat', 'message_board', 'announcement',
                    'reddit', 'facebook']

# Сначала — подсчёт популярности типов по всем монетам с cmc_id
type_counter = Counter()  # тип -> количество монет
coin_to_extra = {}  # coin_id -> list[(type,link)]

coins = pd.read_sql("SELECT id, cmc_id FROM coins WHERE cmc_id IS NOT NULL", conn)
for _, row in coins.iterrows():
    cmc_id_str = str(int(row['cmc_id']))
    info = cmc_info.get(cmc_id_str)
    if not info:
        continue
    urls = info.get('urls') or {}
    seen_types_for_coin = set()
    extras = []

    # Поля, у которых тип в имени поля
    for field in EXTRA_URL_FIELDS:
        for link in urls.get(field, []) or []:
            if field in ('chat', 'message_board', 'announcement'):
                t = classify_url(link) or field
            else:
                t = field
            if t in REQUIRED_SOCIAL_TYPES:
                continue
            extras.append((t, link))
            seen_types_for_coin.add(t)

    coin_to_extra[row['id']] = extras
    for t in seen_types_for_coin:
        type_counter[t] += 1

log.info(f"Распределение типов: {dict(type_counter)}")

# Топ-5
top5 = [t for t, _ in type_counter.most_common(5)]
log.info(f"Топ-5 дополнительных типов socials: {top5}")

# Добавляем ссылки этих типов в socials
for coin_id, extras in coin_to_extra.items():
    extras_top = [{'type': t, 'link': l} for t, l in extras if t in top5]
    if not extras_top:
        continue
    cur.execute("SELECT socials FROM coins WHERE id=?", (coin_id,))
    row = cur.fetchone()
    current = json.loads(row[0]) if row and row[0] else []
    current.extend(extras_top)
    cur.execute("UPDATE coins SET socials=? WHERE id=?",
                (json.dumps(current, ensure_ascii=False), coin_id))

conn.commit()
log.info("Задание 6 завершено: socials обогащены топ-5 типами")

log.info("=== Задание 8: формирование отчёта ===")

report_df = pd.read_sql(
    "SELECT id, symbol, cmc_id, "
    "COALESCE(match_method,'unmatched') AS match_method, "
    "match_details FROM coins",
    conn
)
report_df.to_csv('match_report.csv', index=False, encoding='utf-8')
log.info(f"Отчёт сохранён: match_report.csv ({len(report_df)} строк)")

# Сводная статистика
stats = report_df['match_method'].value_counts().to_dict()
log.info("=== СВОДНАЯ СТАТИСТИКА ===")
log.info(f"Монет до выполнения скрипта: {initial_coins_count}")
log.info(f"Монет после выполнения скрипта: {len(report_df)}")
for method, cnt in stats.items():
    log.info(f"  {method}: {cnt}")

conn.close()
log.info("Скрипт завершён.")
