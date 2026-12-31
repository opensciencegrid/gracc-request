
import multiprocessing
import json
import pika
import sys
from .raw_replayer import RawReplayerFactory
from .summary_replayer import SummaryReplayerFactory
from .transfer_summary import TransferSummaryFactory
import toml
import argparse
import logging
import time

class OverMind:
    """
    Top level class that listens to for requests
    """
    
    def __init__(self, configuration):
        
        self._pool = None
        self._running_jobs = []
        
        # Import the configuration
        self._config = {}
        with open(configuration, 'r') as config_file:
            self._config = toml.loads(config_file.read())
        
        logging.basicConfig(level=logging.DEBUG)
        logging.getLogger("pika").setLevel(logging.WARNING)
        multiprocessing.log_to_stderr()

    
    def run(self):
        """
        Event Loop
        """
        
        self._pool = multiprocessing.Pool(processes=4)
        delay = 1
        try:
            while True:
                self._conn = None
                try:
                    self.createConnection()
                    self._chan.basic_consume(queue=self._config["AMQP"]['queue'],
                                             on_message_callback=self._receiveMsg)
                    self._conn.call_later(10, self.timerEnd)
                    delay = 1
                    self._chan.start_consuming()
                    break
                except (pika.exceptions.AuthenticationError,
                        pika.exceptions.ProbableAuthenticationError,
                        pika.exceptions.ProbableAccessDeniedError,
                        pika.exceptions.IncompatibleProtocolError,
                        pika.exceptions.ConnectionClosedByClient):
                    raise
                except pika.exceptions.AMQPConnectionError as error:
                    # A broker shutdown (320) can be temporary. Surface other
                    # broker rejections instead of retrying bad configuration.
                    if (isinstance(error, pika.exceptions.ConnectionClosedByBroker)
                            and error.reply_code != 320):
                        raise
                    logging.warning("Lost RabbitMQ connection (%s), retrying in %ss",
                                    type(error).__name__, delay)
                finally:
                    if self._conn is not None and self._conn.is_open:
                        try:
                            self._conn.close()
                        except pika.exceptions.AMQPConnectionError:
                            logging.warning("RabbitMQ connection lost during close")

                time.sleep(delay)
                delay = min(2 * delay, 30)
        except KeyboardInterrupt:
            return
        finally:
            self._pool.terminate()
            self._pool.join()

        sys.exit(1)

    def timerEnd(self):
        for job in self._running_jobs:
            if job.ready():
                try:
                    job.get()
                    self._running_jobs.remove(job)
                except Exception as e:
                    logging.exception("Got exception from job")
                    raise
        self._conn.call_later(10, self.timerEnd)


    def createConnection(self):
        self.parameters = pika.URLParameters(self._config['AMQP']['url'])
        self._conn = pika.adapters.blocking_connection.BlockingConnection(self.parameters)
        
        self._chan = self._conn.channel()
        # Create the exchange, if it doesn't already exist
        # TODO: capture exit codes on all these call
        self._chan.exchange_declare(exchange=self._config["AMQP"]['exchange'], exchange_type='direct')
        self._chan.queue_declare(queue=self._config["AMQP"]['queue'])
        self._chan.queue_bind(queue=self._config["AMQP"]['queue'], exchange=self._config["AMQP"]['exchange'])
        #self._chan.queue_declare(queue="request_raw", durable=True, auto_delete=False, exclusive=False)
        
        
    def _receiveMsg(self, channel, method_frame, header_frame, body):
        """
        Receive messages from the RabbitMQ queue
        """
        msg_body = {}
        
        try:
            msg_body = json.loads(body)
        except ValueError as e:
            logging.warning("Unable to json parse the body of the message")
            channel.basic_ack(delivery_tag=method_frame.delivery_tag)
            return
        
        logging.debug("Incoming Message:")
        logging.debug(str(msg_body))
        # TODO: some sort of whitelist, authentication?
        if msg_body['kind'] == 'raw':
            logging.debug("Received raw message, dispatching")
            self._pool.apply_async(RawReplayerFactory, (msg_body, self.parameters, self._config))
            
        elif msg_body['kind'] == 'summary':
            logging.debug("Received summary message, dispatching")
            result = self._pool.apply_async(SummaryReplayerFactory, (msg_body, self._config['AMQP']['url'], self._config))
            try:
                result.get(1)
            except multiprocessing.TimeoutError as te:
                self._running_jobs.append(result)
                pass
            
        elif msg_body['kind'] == 'transfer_summary':
            logging.debug("Received transfer_summary message, dispatching")
            result = self._pool.apply_async(TransferSummaryFactory, (msg_body, self._config['AMQP']['url'], self._config))
            try:
                result.get(1)
            except multiprocessing.TimeoutError as te:
                self._running_jobs.append(result)
                pass
        
        channel.basic_ack(delivery_tag=method_frame.delivery_tag)
        


def main():
    # Parse arguments
    parser = argparse.ArgumentParser(description="GRACC Request Daemon")
    parser.add_argument("-c", "--configuration", help="Configuration file location",
                        default="/etc/graccreq/config.toml", dest='config')
    args = parser.parse_args()
    
    
    # Create and run the OverMind
    overmind = OverMind(args.config)
    overmind.run()
    
    


