import unittest

from src.news.news_fetcher import (
    _compile_company_patterns,
    company_aliases_for_symbol,
    symbol_relevance_match,
)


class BrokerClassDecorationTests(unittest.TestCase):
    def test_spaced_class_has_same_identity_as_compact_form(self):
        for suffix in ('-A', ' - A', ' -B', '- b'):
            with self.subTest(suffix=suffix):
                company = {'company_name': 'GREENLANE HOLDINGS INC' + suffix}
                self.assertEqual(company_aliases_for_symbol('GNLN', company), ('GREENLANE HOLDINGS',))
                self.assertEqual(company_aliases_for_symbol('GNLN', company, include_legal_name=True),
                                 ('GREENLANE HOLDINGS', 'GREENLANE HOLDINGS INC'))
                title = 'Greenlane Holdings announces results'
                self.assertEqual(symbol_relevance_match('GNLN', title=title, metadata=company),
                                 ('company_name', 'title'))
                patterns = _compile_company_patterns(['GNLN'], {'GNLN': company})['GNLN']
                self.assertTrue(any(pattern.search(title.upper()) for pattern in patterns))

    def test_only_known_class_decorations_and_specific_issuers(self):
        for name in ('GREENLANE HOLDINGS INC - C', 'GREENLANE HOLDINGS INC - AB',
                     'GREENLANE HOLDINGS INC - A FUND', 'GREENLANE HOLDINGS - A',
                     'GREENLANE HOLDINGS INC A', 'GREENLANE HOLDINGS INC - US'):
            with self.subTest(name=name):
                self.assertIsNone(symbol_relevance_match('GNLN', title='Greenlane Holdings announces results',
                                                         metadata={'company_name': name}))
        company = {'company_name': 'GREENLANE HOLDINGS INC - A'}
        for title in ('Greenlane announces results', 'Greenlane Renewables', 'GNLN.TO gains'):
            self.assertIsNone(symbol_relevance_match('GNLN', title=title, metadata=company))
