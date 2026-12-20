import asyncio
import logging


def main():
    try:
        from .core import start

        asyncio.run(start())
    except ImportError as e:
        logging.error(f"Import failed: {e}", exc_info=True)
        raise
    except KeyboardInterrupt as e:
        if str(e) == "":
            logging.info("Program interrupted: User canceled")
        else:
            logging.warning(f"Program interrupted: {e}")
    except RuntimeError as e:
        if str(e) == "Event loop is closed":
            logging.warning("Program interrupted: Event loop is closed re-run the program.")
            from .core import start

            asyncio.run(start())
        else:
            raise
    except asyncio.CancelledError:
        pass


if __name__ == "__main__":
    main()
