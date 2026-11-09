from io import BytesIO
import unittest
from unittest.mock import patch

from PIL import Image

from referral_code import (find_referral_code, find_vpbank_sale_code, read_known_referral_code,
                           read_referral_code, reread_referrer_phone)


def ocr_data(*rows):
    fields = ("text", "line_num", "left", "top", "width", "height")
    return {
        "block_num": [1] * len(rows),
        "par_num": [1] * len(rows),
        **dict(zip(fields, zip(*rows))),
    }


class ReferrerPhoneTests(unittest.TestCase):
    def setUp(self):
        self.image = Image.new("L", (500, 500), "white")
        self.fields = (
            ("Mã giới thiệu:", 1, 20, 40, 80, 14),
            ("0985916648", 1, 130, 40, 80, 14),
            ("Người giới thiệu của tôi", 2, 20, 100, 170, 14),
            ("Mã giới thiệu", 3, 20, 140, 80, 14),
        )
        self.phone = ("0537325119", 4, 300, 139, 80, 14)

    def test_rereads_only_the_phone_in_the_referrer_section(self):
        reread = ocr_data(("0337325119", 1, 1, 1, 80, 14))
        with patch("referral_code.recognize_data", return_value=reread) as recognize:
            self.assertEqual(reread_referrer_phone(self.image, ocr_data(*self.fields, self.phone), 1),
                             "0337325119")
        self.assertEqual(recognize.call_count, 2)
        self.assertEqual(recognize.call_args.args[0].size, (282, 84))

    def test_does_not_use_the_phone_above_the_referrer_section(self):
        with patch("referral_code.recognize_data") as recognize:
            self.assertIsNone(reread_referrer_phone(self.image, ocr_data(*self.fields), 1))
        recognize.assert_not_called()

    def test_rejects_conflicting_rereads(self):
        first = ocr_data(("0337325119", 1, 1, 1, 80, 14))
        second = ocr_data(("0537325119", 1, 1, 1, 80, 14))
        with patch("referral_code.recognize_data", side_effect=[first, second]):
            self.assertIsNone(reread_referrer_phone(self.image, ocr_data(*self.fields, self.phone), 1))

    def test_uses_gray_image_when_sharpening_garbles_the_label(self):
        image = BytesIO()
        self.image.save(image, format="PNG")
        field = ("Mã gidi thiệu", 3, 20, 140, 80, 14)
        phone = ("0919803535", 4, 300, 139, 80, 14)
        sharpened = ocr_data(*self.fields[:-1], field, phone)
        gray = ocr_data(*self.fields, phone)
        reread = ocr_data(("0919803535", 1, 1, 1, 80, 14))
        with (patch("referral_code.read_image_details", return_value={"text": "", "screen_detected": False}),
              patch("referral_code.recognize_data", side_effect=[sharpened, gray, reread, reread])):
            self.assertEqual(read_referral_code(image), "0919803535")

    def test_both_modes_reread_the_phone_under_the_vcb_referrer_label(self):
        image = BytesIO()
        self.image.save(image, format="PNG")
        label = "Thông tin người giới thiệu (nếu có)"
        primary = {"text": label + "\n0558485657", "screen_detected": False}
        page = ocr_data((label, 1, 25, 100, 230, 16), ("0558485657", 2, 25, 122, 105, 14),
                        ("0919803535", 3, 25, 195, 105, 14))
        reread = ocr_data(("0358483657", 1, 1, 1, 105, 14))
        with (patch("referral_code.read_image_details", return_value=primary),
              patch("referral_code.recognize_data", side_effect=[page, reread, reread, page, page, reread, reread])):
            self.assertEqual(read_referral_code(image), "0358483657")
            self.assertEqual(read_known_referral_code(image, {"0358483657"}), "0358483657")


class VPBankSaleTests(unittest.TestCase):
    def test_uses_dao_sale_when_two_image_variants_agree(self):
        image = BytesIO()
        Image.new("L", (500, 500), "white").save(image, format="PNG")
        primary = {"text": "VPBANK\nDAO SALE\n28105\nNGUYEN VAN LUONG\nMÃ GIỚI THIỆU",
                   "screen_detected": False}
        for gray_code, expected in [("28103", "28103"), ("28105", None)]:
            with self.subTest(gray_code=gray_code):
                sharpened = ocr_data(("VPBANK", 1, 20, 40, 80, 14), ("2 DAO SALE", 2, 20, 100, 80, 14),
                                     ("28103", 3, 20, 140, 80, 14))
                gray = ocr_data(("VPBANK", 1, 20, 40, 80, 14), ("DAO SALE", 2, 20, 100, 80, 14),
                                (gray_code, 3, 20, 140, 80, 14))
                with (patch("referral_code.read_image_details", return_value=primary),
                      patch("referral_code.recognize_data", side_effect=[sharpened, gray])):
                    self.assertEqual(read_referral_code(image), expected)

    def test_dao_sale_requires_vpbank_and_the_number_immediately_below(self):
        self.assertIsNone(find_vpbank_sale_code("DAO SALE\n28103"))
        self.assertIsNone(find_vpbank_sale_code("VPBANK\nDAO SALE\nNGUYEN VAN LUONG\n28103"))


class VikkiReferrerTests(unittest.TestCase):
    def test_reads_the_nine_digit_code_after_the_name(self):
        for details in ("Nguyễn Thị Mai - 398818002", "&\nNguyễn Thị Mai = 398818002",
                        "Nguyễn Thị Mai\n398818002"):
            with self.subTest(details=details):
                text = "Vikki\nSố Căn cước\n123456789012\nNgười giới thiệu\n" + details
                self.assertEqual(find_referral_code(text), "398818002")

    def test_requires_vikki_and_the_referrer_field(self):
        self.assertIsNone(find_referral_code("Người giới thiệu\nNguyễn Thị Mai - 398818002"))
        self.assertIsNone(find_referral_code("Vikki\nSố Căn cước\n123456789\nNgười giới thiệu\nNguyễn Thị Mai"))
        self.assertIsNone(find_referral_code("Vikki\nNgười giới thiệu\nSố CMND\n123456789"))


class ReferralSectionTests(unittest.TestCase):
    def test_prioritizes_code_inside_referral_section_over_email_above_it(self):
        for details, expected in (("Dao Sale\n28103", "28103"), ("K380", "K380")):
            with self.subTest(details=details):
                text = f"demo182@example.com\nThông tin giới thiệu\n{details}\nNGUYEN VAN LUONG"
                self.assertEqual(find_referral_code(text), expected)

    def test_stops_at_an_unrelated_field(self):
        text = "demo182@example.com\nThông tin giới thiệu\nSố điện thoại\n12345678"
        self.assertIsNone(find_referral_code(text))
