import unittest

from tuturu.regions import parse_regions, parse_suggest


class RegionsTest(unittest.TestCase):
    def test_regions_page(self):
        page = ('<a href="https://avia.tutu.ru/">Авиабилеты</a><a class="x" href="https://rostov-na-donu.tutu.ru/">'
                '<span>Ростов-на-Дону</span></a><a href="https://omsk.tutu.ru/">Омск</a>')
        self.assertEqual(parse_regions(page), {"rostov-na-donu": "Ростов-на-Дону", "omsk": "Омск"})

    def test_suggest_with_namesakes(self):
        text = ('[{"geoId":1,"value":"2024000-samara","label":"Самара"},'
                '{"geoId":2,"value":"2024047-samara|46594-voronezh","label":"о.п. 52 км"}]')
        self.assertEqual(parse_suggest(text), {"2024000": "Самара", "2024047": "о.п. 52 км", "46594": "о.п. 52 км"})
        self.assertEqual(parse_suggest(text, "voronezh"), {"46594": "о.п. 52 км"})


if __name__ == "__main__":
    unittest.main()
