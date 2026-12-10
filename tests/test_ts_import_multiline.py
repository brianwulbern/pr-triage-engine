import unittest

from prtriage import ts_import as Q


AUTH = ("import randomString from './utils/random';\n"
        "import {\n"
        "\tlogIn,\n"
        "\tlogOut,\n"
        "\tuserData,\n"
        "} from './utils/session';\n"
        "import {PAGE_URLS} from './utils/urls';\n")


class JoinsAMultiLineImport(unittest.TestCase):
    def test_name_goes_into_the_existing_block_in_order(self):
        out = Q.insert_ts_import(AUTH, "switchUser", "./utils/session", False)
        self.assertEqual(out, AUTH.replace("\tlogOut,\n",
                                           "\tlogOut,\n\tswitchUser,\n"))
        self.assertEqual(out.count("from './utils/session'"), 1)

    def test_keeps_the_block_indent(self):
        t = "import {\n  a,\n  c,\n} from './m';\n"
        self.assertEqual(Q.insert_ts_import(t, "b", "./m", False),
                         "import {\n  a,\n  b,\n  c,\n} from './m';\n")

    def test_a_joined_line_past_the_print_width_breaks_into_a_block(self):
        t = "import {aaaaaaaaaaaaaaaaaaaa, cccccccccccccccccccc} from '../../../utils/someModule';\n"
        out = Q.insert_ts_import(t, "bbbbbbbbbbbbbbbbbbbb", "../../../utils/someModule", False)
        self.assertEqual(out, "import {\n\taaaaaaaaaaaaaaaaaaaa,\n\tbbbbbbbbbbbbbbbbbbbb,\n"
                              "\tcccccccccccccccccccc,\n} from '../../../utils/someModule';\n")

    def test_a_short_joined_line_stays_on_one_line(self):
        t = "import {b, d} from './m';\n"
        self.assertEqual(Q.insert_ts_import(t, "c", "./m", False), "import {b, c, d} from './m';\n")


if __name__ == "__main__":
    unittest.main()
