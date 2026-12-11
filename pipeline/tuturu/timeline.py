"""Перевод времён 'HH:MM' со страницы поезда в полные дату и время.

На view.php у остановок есть только время суток. Дату даёт «якорь»: точное время
отправления этого поезда с какой-то станции из API станции. От якоря идём вперёд и назад
по маршруту и прибавляем (или отнимаем) сутки, когда время «переваливает» через полночь.

Ограничение: все времена считаются в часовом поясе якоря. Для поездов, пересекающих
границу часовых поясов, это нужно будет уточнить (см. PLAN.md, фаза 1.5).
"""

from __future__ import annotations

from datetime import datetime, time, timedelta

from .parse import TrainStop


class AnchorError(ValueError):
    """Не нашли станцию-якорь среди остановок поезда."""


def _at(day_ref: datetime, hhmm: str) -> datetime:
    hours, minutes = map(int, hhmm.split(":"))
    return datetime.combine(day_ref.date(), time(hours, minutes), tzinfo=day_ref.tzinfo)


def absolute_times(
    stops: list[TrainStop], anchor_code: str, anchor_time: datetime
) -> list[tuple[datetime | None, datetime | None]]:
    """Для каждой остановки вернуть (прибытие, отправление); (None, None) — проезд без остановки.

    На странице поезда одно время на станцию (у конечной — прибытие), поэтому
    при одном времени прибытие и отправление совпадают; при двух — первое прибытие.
    """
    anchor_idx = _find_anchor(stops, anchor_code, anchor_time)
    result: list[tuple[datetime | None, datetime | None]] = [(None, None)] * len(stops)

    # Якорь: время из API надёжнее, но на странице может быть другим (опоздание, правка).
    anchor_stop = stops[anchor_idx]
    anchor_dep = _at(anchor_time, anchor_stop.times[-1])
    anchor_dep = min((anchor_dep + timedelta(days=d) for d in (-1, 0, 1)),
                     key=lambda t: abs(t - anchor_time))
    arr = _at(anchor_dep, anchor_stop.times[0])
    if arr > anchor_dep:
        arr -= timedelta(days=1)
    result[anchor_idx] = (arr, anchor_dep)

    previous = anchor_dep  # вперёд по маршруту
    for i in range(anchor_idx + 1, len(stops)):
        moments = []
        for hhmm in stops[i].times:
            moment = _at(previous, hhmm)
            if moment < previous:
                moment += timedelta(days=1)
            moments.append(moment)
            previous = moment
        if moments:
            result[i] = (moments[0], moments[-1])

    following = arr  # назад по маршруту
    for i in range(anchor_idx - 1, -1, -1):
        moments = []
        for hhmm in reversed(stops[i].times):
            moment = _at(following, hhmm)
            if moment > following:
                moment -= timedelta(days=1)
            moments.append(moment)
            following = moment
        if moments:
            result[i] = (moments[-1], moments[0])
    return result


def _find_anchor(stops: list[TrainStop], code: str, when: datetime) -> int:
    candidates = [i for i, s in enumerate(stops) if s.station_code == code and s.times]
    if not candidates:
        raise AnchorError(f"станции {code} нет среди остановок поезда")
    if len(candidates) == 1:
        return candidates[0]

    # Кольцевые маршруты: станция встречается дважды — берём ближайшую по времени суток.
    def distance(i: int) -> int:
        h, m = map(int, stops[i].times[-1].split(":"))
        delta = abs((h * 60 + m) - (when.hour * 60 + when.minute))
        return min(delta, 1440 - delta)

    return min(candidates, key=distance)
