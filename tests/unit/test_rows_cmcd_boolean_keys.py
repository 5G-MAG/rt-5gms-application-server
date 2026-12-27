# Tests of the Boolean keys of the CMCD information that the AS reports at reference point M3d: su of the request information (table 11.4.3.3.2-3 of TS 26.512) and bs of the status
# information (table 11.4.3.3.2-4), of type boolean in the data types of TS26512_ClientData.yaml. A Boolean of the CMCD payload is a bare key (true), ?1 or ?0 (RFC 8941 clause 3.3.6):
# a String in quotation marks is no Boolean. The reporter of the AS is driven with the CMCD request headers of a client, a clock of the test and a mock AF, and every report is
# validated against the pinned OpenAPI file. Each test carries the identifier of the requirement row that it proves.
# License: 5G-MAG Public License (v1.0)
import unittest

from tests.unit.test_rows_cmcd_keys import KeyChecks


class BooleanKeys(KeyChecks):
    def test_94326185e0cf_su_is_the_start_up_flag_as_a_boolean(self):
        self.check_boolean('request', 'su')

    def test_724b0316a465_bs_is_the_buffer_starvation_flag_as_a_boolean(self):
        self.check_boolean('status', 'bs')


if __name__ == '__main__':
    unittest.main()
