import uuid

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('tests', '0002_document_notes'),
    ]

    operations = [
        migrations.CreateModel(
            name='SmallRef',
            fields=[
                ('id', models.SmallAutoField(primary_key=True, serialize=False)),
                ('name', models.CharField(blank=True, max_length=40)),
            ],
        ),
        migrations.CreateModel(
            name='UuidRef',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, primary_key=True, serialize=False)),
                ('name', models.CharField(blank=True, max_length=40)),
            ],
        ),
        migrations.CreateModel(
            name='Parcel',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('label', models.CharField(blank=True, max_length=40)),
                ('note', models.TextField(blank=True)),
                ('flag', models.BooleanField(default=False)),
                ('small', models.SmallIntegerField(blank=True, null=True)),
                ('positive_small', models.PositiveSmallIntegerField(blank=True, null=True)),
                ('number', models.IntegerField(blank=True, null=True)),
                ('positive', models.PositiveIntegerField(blank=True, null=True)),
                ('big', models.BigIntegerField(blank=True, null=True)),
                ('positive_big', models.PositiveBigIntegerField(blank=True, null=True)),
                ('year', models.IntegerField(blank=True, null=True)),
                ('amount', models.DecimalField(blank=True, decimal_places=2, max_digits=8, null=True)),
                ('ratio', models.FloatField(blank=True, null=True)),
                ('day', models.DateField(blank=True, null=True)),
                ('moment', models.DateTimeField(blank=True, null=True)),
                ('clock', models.TimeField(blank=True, null=True)),
                ('span', models.DurationField(blank=True, null=True)),
                ('uid', models.UUIDField(blank=True, null=True)),
                ('address', models.GenericIPAddressField(blank=True, null=True)),
                ('address_v4', models.GenericIPAddressField(blank=True, null=True, protocol='IPv4')),
                ('kind', models.CharField(blank=True, choices=[('a', 'A'), ('b', 'B')], max_length=10)),
                ('grouped', models.CharField(blank=True, choices=[('Group', [('x', 'X'), ('y', 'Y')]), ('z', 'Z')], max_length=10)),
                ('rating', models.IntegerField(blank=True, choices=[(1, 'Low'), (2, 'High')], null=True)),
                ('folder', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='parcels', to='tests.folder')),
                ('parent', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='children', to='tests.parcel')),
                ('small_ref', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='parcels', to='tests.smallref')),
                ('tags', models.ManyToManyField(blank=True, related_name='parcels', to='tests.tag')),
                ('uuid_ref', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='parcels', to='tests.uuidref')),
            ],
        ),
    ]
