import requests
import pandas as pd
from bs4 import BeautifulSoup
from datetime import timedelta
from tabulate import tabulate


def get_cbr_rates(symbol: str, start_date: str, end_date: str) -> pd.DataFrame:
    """
    Возвращает DataFrame с курсами валют ЦБ РФ за указанный период.

    Args:
        symbol (str): Код валюты, например "USD", "EUR".
        start_date (str): Дата начала периода в формате "DD.MM.YYYY".
        end_date (str): Дата окончания периода в формате "DD.MM.YYYY".

    Returns:
        pd.DataFrame: Колонки ["date", "symbol", "rate"].

    Raises:
        ValueError: При некорректных параметрах, если нет данных по тикеру или сайт недоступен.
    """

    # Очищаем пробелы и приводим к верхнему регистру
    symbol = symbol.strip().upper()

    # Проверяем, что символ состоит ровно из 3 букв
    if len(symbol) != 3:
        raise ValueError("symbol должен быть строкой длиной ровно 3 символа, например 'USD'")

    # Парсинг и валидация дат
    try:
        start = pd.to_datetime(start_date, format="%d.%m.%Y", errors='raise')
    except Exception:
        raise ValueError(f"start_date '{start_date}' не соответствует формату DD.MM.YYYY")

    try:
        end = pd.to_datetime(end_date, format="%d.%m.%Y", errors='raise')
    except Exception:
        raise ValueError(f"end_date '{end_date}' не соответствует формату DD.MM.YYYY")

    # Получаем сегодняшнюю дату для проверки диапазона
    today = pd.Timestamp.today().normalize()

    # Проверяем, что начальная дата <= конечной даты
    if start > end:
        raise ValueError("Дата начала не может быть позже даты окончания")

    # Проверяем, что конечная дата не позже текущей даты
    if end > today:
        raise ValueError("Дата окончания не может быть позднее текущей даты")

    # Ограничение диапазона до 365 дней, чтобы не перегружать сайт ЦБ
    if (end - start).days > 365:
        raise ValueError("Диапазон дат слишком большой (максимум 365 дней)")

    # Сбор данных по дням
    records = []
    current_date = start

    while current_date <= end:
        date_str = current_date.strftime("%d.%m.%Y")

        url = "https://www.cbr.ru/currency_base/daily/"
        params = {"date_req": date_str}

        # Выполняем HTTP-запрос к сайту ЦБ РФ
        try:
            response = requests.get(url, params=params, timeout=10)
            response.raise_for_status()
            response.encoding = "utf-8"
        except requests.RequestException as e:
            raise ValueError(f"Не удалось получить данные с сайта ЦБ РФ: {e}")

        # Парсим HTML таблицу с курсами
        soup = BeautifulSoup(response.text, "html.parser")
        table = soup.find("table", class_="data")

        if not table:
            raise ValueError(f"Таблица с курсами на {date_str} не найдена на сайте ЦБ РФ")

        rows = table.find_all("tr")[1:]
        found = False

        for row in rows:
            cols = [col.text.strip() for col in row.find_all("td")]

            # Ищем нужную валюту по символу
            if len(cols) >= 5 and cols[1].upper() == symbol:
                nominal = int(cols[2])
                rate = float(cols[4].replace(",", ".")) / nominal

                records.append({
                    "date": current_date.strftime("%d.%m.%Y"),
                    "symbol": symbol,
                    "rate": rate
                })
                found = True
                break

        if not found:
            raise ValueError(f"Курс валюты '{symbol}' на {date_str} не найден")

        current_date += timedelta(days=1)

    # Создаём DataFrame с результатами
    df = pd.DataFrame(records)
    return df


def test_get_cbr_rates():
    """
    Тестовая функция, которая собирает курсы нескольких валют за последние 7 дней
    и выводит их в красивой таблице с помощью tabulate.
    """
    today = pd.Timestamp.today().normalize()
    start_date = (today - timedelta(days=7)).strftime("%d.%m.%Y")
    end_date = today.strftime("%d.%m.%Y")
    symbols = ["USD", "EUR", "GBP", "CHF", "CNY"]

    for symbol in symbols:
        print(f"Курсы валюты {symbol} с {start_date} по {end_date}")
        df = get_cbr_rates(symbol, start_date, end_date)
        # Красивый вывод таблицы в консоли
        print(tabulate(df, headers="keys", tablefmt="grid", showindex=False))
        print()


if __name__ == "__main__":
    test_get_cbr_rates()
