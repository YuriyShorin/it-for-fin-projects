import sqlite3
import pandas as pd
import numpy as np
from sortedcontainers import SortedDict


def _hhmmss_to_seconds(raw_time):
    """HHMMSS -> секунды от начала дня"""
    hours = raw_time // 10000
    minutes = (raw_time // 100) % 100
    seconds = raw_time % 100

    return hours * 3600 + minutes * 60 + seconds


def _hhmmssZZZ_to_ms(raw_time):
    """HHMMSSZZZ -> миллисекунды от начала дня"""
    milliseconds = raw_time % 1000
    time_without_ms = raw_time // 1000

    hours = time_without_ms // 10000
    minutes = (time_without_ms // 100) % 100
    seconds = time_without_ms % 100

    return ((hours * 3600 + minutes * 60 + seconds) * 1000) + milliseconds


def _date_from_table(table_name):
    """
    Извлекаем дату из имени таблицы вида:
    trades_YYYYMMDD или orders_YYYYMMDD
    """
    digits = ''.join(ch for ch in table_name if ch.isdigit())

    if len(digits) >= 8:
        return pd.Timestamp(digits[:8])

    return pd.Timestamp('2000-01-01')


def build_candles(db_path, table_name, seccode, freq='1min'):
    """
    Формирует свечи OHLCV.

    Параметры:
        db_path   : путь к tradelog.sqlite
        table_name: имя таблицы торгового дня
        seccode   : код инструмента
        freq      : частота агрегации

    Возвращает:
        DataFrame с колонками:
        [Time, Open, High, Low, Close, Volume]
    """

    connection = sqlite3.connect(db_path)

    query = f"""
        SELECT TIME, PRICE, VOLUME
        FROM "{table_name}"
        WHERE SECCODE = ?
        ORDER BY TRADENO
    """

    trades_df = pd.read_sql_query(
        query,
        connection,
        params=(seccode,)
    )

    connection.close()

    if trades_df.empty:
        return pd.DataFrame(
            columns=['Time', 'Open', 'High', 'Low', 'Close', 'Volume']
        )

    trading_date = _date_from_table(table_name)

    seconds_from_midnight = trades_df['TIME'].apply(
        _hhmmss_to_seconds
    )

    trades_df['timestamp'] = (
            trading_date +
            pd.to_timedelta(seconds_from_midnight, unit='s')
    )

    trades_df = trades_df.set_index('timestamp')

    candles_df = trades_df['PRICE'].resample(freq).ohlc()

    candles_df['Volume'] = (
        trades_df['VOLUME']
        .resample(freq)
        .sum()
    )

    candles_df = candles_df.dropna(subset=['open'])

    candles_df = candles_df.reset_index().rename(columns={
        'timestamp': 'Time',
        'open': 'Open',
        'high': 'High',
        'low': 'Low',
        'close': 'Close'
    })

    return candles_df[
        ['Time', 'Open', 'High', 'Low', 'Close', 'Volume']
    ]


def build_bbo_snapshots(
        db_path,
        table_name,
        seccode,
        freq_sec=1
):
    """
    Формирует срезы лучших bid/ask.

    Алгоритм:
      - Идём по событиям в хронологическом порядке.
      - Поддерживаем два стакана:
            bid_book и ask_book
      - ACTION=1: добавление заявки
      - ACTION=2: частичное исполнение
      - ACTION=0: снятие заявки
      - При смене временного интервала
        фиксируем best bid / best ask
    """

    connection = sqlite3.connect(db_path)

    query = f"""
        SELECT BUYSELL,
               TIME,
               ORDERNO,
               ACTION,
               PRICE,
               VOLUME
        FROM "{table_name}"
        WHERE SECCODE = ?
        ORDER BY NO
    """

    cursor = connection.cursor()

    cursor.execute(query, (seccode,))

    order_events = cursor.fetchall()

    connection.close()

    if not order_events:
        return pd.DataFrame(
            columns=['Time', 'BestBid', 'BestAsk']
        )

    # Стаканы заявок:
    # цена -> суммарный объём

    bid_book = SortedDict()
    ask_book = SortedDict()

    # Активные заявки:
    # order_no -> [side, price, remaining_volume]

    active_orders = {}

    snapshots = []

    previous_bucket = None

    def add_to_book(side, price, volume):
        book = bid_book if side == 'B' else ask_book

        book[price] = book.get(price, 0) + volume

    def remove_from_book(side, price, volume):
        book = bid_book if side == 'B' else ask_book

        remaining_volume_at_price = (
                book.get(price, 0) - volume
        )

        if remaining_volume_at_price <= 0:
            book.pop(price, None)
        else:
            book[price] = remaining_volume_at_price

    def get_best_bid_ask():
        best_bid = (
            bid_book.peekitem(-1)[0]
            if bid_book else np.nan
        )

        best_ask = (
            ask_book.peekitem(0)[0]
            if ask_book else np.nan
        )

        return best_bid, best_ask

    interval_ms = freq_sec * 1000

    for (
            side,
            raw_time,
            order_no,
            action,
            price,
            volume
    ) in order_events:

        timestamp_ms = _hhmmssZZZ_to_ms(raw_time)

        current_bucket = timestamp_ms // interval_ms

        # Переход в новый интервал

        if previous_bucket is None:
            previous_bucket = current_bucket

        elif current_bucket != previous_bucket:

            best_bid, best_ask = get_best_bid_ask()

            for bucket in range(
                    previous_bucket,
                    current_bucket
            ):
                snapshots.append(
                    (bucket, best_bid, best_ask)
                )

            previous_bucket = current_bucket

        # ACTION = 1 -> постановка заявки

        if action == 1:

            active_orders[order_no] = [
                side,
                price,
                volume
            ]

            add_to_book(side, price, volume)

        # ACTION = 2 -> сделка

        elif action == 2:

            if order_no in active_orders:

                (
                    order_side,
                    order_price,
                    remaining_volume
                ) = active_orders[order_no]

                new_remaining_volume = (
                        remaining_volume - volume
                )

                remove_from_book(
                    order_side,
                    order_price,
                    volume
                )

                if new_remaining_volume <= 0:
                    active_orders.pop(order_no, None)

                else:
                    active_orders[order_no][2] = (
                        new_remaining_volume
                    )

        # ACTION = 0 -> снятие заявки

        elif action == 0:

            if order_no in active_orders:

                (
                    order_side,
                    order_price,
                    remaining_volume
                ) = active_orders.pop(order_no)

                remove_from_book(
                    order_side,
                    order_price,
                    remaining_volume
                )

    # Финальный snapshot

    best_bid, best_ask = get_best_bid_ask()

    snapshots.append(
        (previous_bucket, best_bid, best_ask)
    )

    trading_date = _date_from_table(table_name)

    snapshots_df = pd.DataFrame(
        snapshots,
        columns=['bucket', 'BestBid', 'BestAsk']
    )

    snapshots_df['Time'] = (
            trading_date +
            pd.to_timedelta(
                snapshots_df['bucket'] * freq_sec,
                unit='s'
            )
    )

    return snapshots_df[
        ['Time', 'BestBid', 'BestAsk']
    ]


if __name__ == '__main__':

    candles_df = build_candles(
        'tradelog.sqlite',
        '20150401',
        seccode='SBER',
        freq='1min'
    )

    print(candles_df.head())

    bbo_df = build_bbo_snapshots(
        'orderlog.sqlite',
        '20150420',
        seccode='SBER',
        freq_sec=1
    )

    print(bbo_df.head())