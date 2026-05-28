import sqlite3
import pandas as pd
import numpy as np

# Подключение к базе данных
conn = sqlite3.connect('w2_database.sqlite')

exchange = pd.read_sql("SELECT * FROM exchange", conn)
market = pd.read_sql("SELECT * FROM market", conn)
instrument = pd.read_sql("SELECT * FROM instrument", conn)
currency = pd.read_sql("SELECT * FROM currency", conn)

for name, df in [('exchange', exchange), ('market', market),
                 ('instrument', instrument), ('currency', currency)]:
    print(f"\n--- {name} ---")
    print(f"Строк: {len(df)}, Колонок: {df.shape[1]}")
    print(df.dtypes)
    print(df.head(2))

# Приводим is_fiat (integer 0/1) и is_stable (text TRUE/FALSE) к bool
currency['is_fiat'] = currency['is_fiat'].astype(bool)
currency['is_stable'] = (
    currency['is_stable'].astype(str).str.upper()
    .map({'TRUE': True, 'FALSE': False})
    .fillna(False).astype(bool)
)

fiat_currencies = currency[currency['is_fiat']]
stable_currencies = currency[currency['is_stable']]

print("\nФиатные валюты:")
print(fiat_currencies)
print("\nСтейблкоины:")
print(stable_currencies)

intersection = currency[currency['is_fiat'] & currency['is_stable']]
print(f"\nПересечение fiat и stable: {len(intersection)} валют")

inst_check = (
    instrument
    .merge(currency[['id', 'symbol']]
           .rename(columns={'id': 'base_currency_id', 'symbol': 'base_symbol'}),
           on='base_currency_id', how='left')
    .merge(currency[['id', 'symbol']]
           .rename(columns={'id': 'quote_currency_id', 'symbol': 'quote_symbol'}),
           on='quote_currency_id', how='left')
)
inst_check['expected_symbol'] = inst_check['base_symbol'] + inst_check['quote_symbol']

wrong = inst_check[inst_check['symbol'] != inst_check['expected_symbol']]
print(f"Инструментов с ошибочными символами: {len(wrong)}")
print(wrong[['id', 'symbol', 'expected_symbol']].head())

# Исправляем таблицу instrument
instrument = instrument.merge(
    inst_check[['id', 'expected_symbol']], on='id', how='left'
)
instrument['symbol'] = instrument['expected_symbol']
instrument = instrument.drop(columns=['expected_symbol'])

database = (
    market.rename(columns={'symbol': 'market_symbol', 'id': 'market_id'})
    .merge(
        instrument.rename(columns={'id': 'instrument_id',
                                   'symbol': 'instrument_symbol'}),
        on='instrument_id', how='left'
    )
    .merge(
        currency[['id', 'symbol', 'is_fiat', 'is_stable']]
        .rename(columns={'id': 'base_currency_id', 'symbol': 'base_symbol',
                         'is_fiat': 'base_is_fiat',
                         'is_stable': 'base_is_stable'}),
        on='base_currency_id', how='left'
    )
    .merge(
        currency[['id', 'symbol', 'is_fiat', 'is_stable']]
        .rename(columns={'id': 'quote_currency_id', 'symbol': 'quote_symbol',
                         'is_fiat': 'quote_is_fiat',
                         'is_stable': 'quote_is_stable'}),
        on='quote_currency_id', how='left'
    )
    .merge(
        exchange.rename(columns={'id': 'exchange_id', 'name': 'exchange_name',
                                 'country': 'exchange_country'}),
        on='exchange_id', how='left'
    )
)

print(f"Размер мастер-таблицы: {database.shape}")
print(database.head())

inactive_instruments = instrument[~instrument['id'].isin(market['instrument_id'])]
print(f"Инструментов без рынков: {len(inactive_instruments)}")

used_currency_ids = (set(database['base_currency_id'])
                     .union(set(database['quote_currency_id'])))
unused_currencies = currency[~currency['id'].isin(used_currency_ids)]
print(f"Валют без рынков: {len(unused_currencies)}")
print(unused_currencies)

# Классификация ролей
base_ids = set(instrument['base_currency_id'])
quote_ids = set(instrument['quote_currency_id'])


def role(cid):
    in_base = cid in base_ids
    in_quote = cid in quote_ids
    if in_base and in_quote:
        return 'both'
    if in_base:
        return 'only_base'
    if in_quote:
        return 'only_quote'
    return 'unused'


currency['role'] = currency['id'].apply(role)
print("\nРаспределение ролей валют:")
print(currency['role'].value_counts())

# Сабсет: валюты, встречающиеся как quote
quote_currencies = currency[currency['id'].isin(quote_ids)].copy()

# Поле type (типы непересекающиеся)
quote_currencies['type'] = np.select(
    [quote_currencies['is_fiat'], quote_currencies['is_stable']],
    ['fiat_quote', 'stable_quote'],
    default='crypto_quote'
)
print("\nТипы quote-валют:")
print(quote_currencies['type'].value_counts())

# Статистика по quote-валютам
quote_stats = (
    database.groupby('quote_symbol')
    .agg(n_markets=('market_id', 'count'),
         n_exchanges=('exchange_id', 'nunique'),
         n_bases=('base_currency_id', 'nunique'))
    .sort_values('n_markets', ascending=False)
    .reset_index()
)
print("\nСтатистика по quote-валютам:")
print(quote_stats)

# Топ-5 quote-валют среди стейблкоинов (единый пайплайн)
top5_stable = (
    database.query("quote_is_stable == True")
    .groupby('quote_symbol')
    .agg(n_exchanges=('exchange_id', 'nunique'))
    .sort_values('n_exchanges', ascending=False)
    .head(5)
)
print("\nТоп-5 stable quote-валют по числу бирж:")
print(top5_stable)

exchange_profile = (
    database.groupby('exchange_name')
    .apply(lambda d: pd.Series({
        'n_markets': len(d),
        'n_base': d['base_currency_id'].nunique(),
        'n_quote': d['quote_currency_id'].nunique(),
        'n_fiat_quote': d.loc[d['quote_is_fiat'], 'quote_currency_id'].nunique(),
        'n_stable_quote': d.loc[d['quote_is_stable'], 'quote_currency_id'].nunique(),
        'fiat_quotes': ', '.join(sorted(d.loc[d['quote_is_fiat'],
        'quote_symbol'].unique()))
    }))
    .reset_index()
)
print(exchange_profile)

# Для каждой base-валюты — на скольких биржах торгуется
base_exchanges = (
    database.groupby('base_currency_id')['exchange_id'].nunique()
    .rename('n_exchanges_for_base')
)

db = database.merge(base_exchanges, on='base_currency_id', how='left')

# Веса по числу бирж, на которых торгуется base-валюта
conditions = [
    db['n_exchanges_for_base'] == 1,
    db['n_exchanges_for_base'] == 2,
    db['n_exchanges_for_base'].between(3, 5),
    db['n_exchanges_for_base'] >= 6,
]
weights = [1.0, 0.5, 0.2, 0.05]
db['weight'] = np.select(conditions, weights, default=0)

# Уникальные пары (биржа, base-валюта), чтобы не считать base несколько раз
unique_pairs = db.drop_duplicates(subset=['exchange_id', 'base_currency_id'])

ranking = (
    unique_pairs.groupby('exchange_name')['weight'].sum()
    .reset_index(name='score')
    .sort_values('score', ascending=False)
)

print(ranking)

conn.close()
