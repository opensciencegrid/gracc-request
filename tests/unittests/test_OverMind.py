import unittest
from unittest.mock import Mock, call, patch

import pika

from graccreq.OverMind import OverMind


class TestOverMind(unittest.TestCase):

    def setUp(self):
        self.agent = OverMind.__new__(OverMind)
        self.agent._config = {'AMQP': {'url': 'amqp://localhost',
                                       'queue': 'requests',
                                       'exchange': 'requests'}}
        self.pool = self.replace('multiprocessing.Pool')
        self.sleep = self.replace('time.sleep')
        self.connect = self.replace('pika.adapters.blocking_connection.BlockingConnection')

    def replace(self, name):
        patcher = patch('graccreq.OverMind.' + name)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def test_reconnects_on_startup_and_during_consumption(self):
        first, second = Mock(), Mock()
        first.channel.return_value.start_consuming.side_effect = pika.exceptions.StreamLostError()
        second.channel.return_value.start_consuming.side_effect = KeyboardInterrupt
        self.connect.side_effect = [pika.exceptions.AMQPConnectionError(), first, second]

        self.agent.run()

        self.pool.assert_called_once_with(processes=4)
        self.assertEqual(self.sleep.call_count, 2)
        for connection in (first, second):
            channel = connection.channel.return_value
            channel.basic_consume.assert_called_once_with(
                queue='requests', on_message_callback=self.agent._receiveMsg)
            connection.call_later.assert_called_once_with(10, self.agent.timerEnd)
            connection.close.assert_called_once_with()

    def test_bounded_backoff_can_be_interrupted(self):
        self.connect.side_effect = pika.exceptions.AMQPConnectionError()
        self.sleep.side_effect = [None] * 6 + [KeyboardInterrupt]

        self.agent.run()

        self.assertEqual(self.sleep.call_args_list, [
            call(delay) for delay in (1, 2, 4, 8, 16, 30, 30)])
        self.pool.return_value.terminate.assert_called_once_with()
        self.pool.return_value.join.assert_called_once_with()

    def test_does_not_retry_broker_permission_errors(self):
        self.connect.side_effect = pika.exceptions.ConnectionClosedByBroker(403, 'denied')
        with self.assertRaises(pika.exceptions.ConnectionClosedByBroker):
            self.agent.run()
        self.sleep.assert_not_called()

    def test_temporary_shutdown_and_lost_connection_during_cleanup(self):
        first, second = Mock(), Mock()
        first.channel.return_value.basic_consume.side_effect = (
            pika.exceptions.ConnectionClosedByBroker(320, 'shutdown'))
        first.close.side_effect = pika.exceptions.StreamLostError()
        second.channel.return_value.start_consuming.side_effect = KeyboardInterrupt
        second.is_open = False
        self.connect.side_effect = [first, second]

        self.agent.run()

        self.sleep.assert_called_once_with(1)
        first.call_later.assert_not_called()
        second.close.assert_not_called()

    def test_rejects_invalid_credentials_without_retry(self):
        self.connect.side_effect = pika.exceptions.ProbableAuthenticationError()
        with self.assertRaises(pika.exceptions.ProbableAuthenticationError):
            self.agent.run()
        self.sleep.assert_not_called()

    def test_does_not_retry_unrelated_errors(self):
        connection = self.connect.return_value
        connection.channel.return_value.start_consuming.side_effect = ValueError()
        with self.assertRaises(ValueError):
            self.agent.run()
        self.sleep.assert_not_called()
        connection.close.assert_called_once_with()
