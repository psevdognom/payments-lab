import aio_pika


async def create_queue() -> None:
    connection = await aio_pika.connect_robust("amqp://lab:lab-local@localhost/")
    async with connection:
        channel = await connection.channel()
        await channel.declare_queue("hello", durable=True)


async def main() -> None:
    await create_queue()
    connection = await aio_pika.connect_robust("amqp://lab:lab-local@localhost/")
    async with connection:
        channel = await connection.channel()
        message_body = b"Hello World!"

        # Публикация через обменник по умолчанию (routing_key = имя очереди)
        await channel.default_exchange.publish(
            aio_pika.Message(body=message_body),
            routing_key="hello",
        )


if __name__ == "__main__":
    import asyncio

    asyncio.run(main())
