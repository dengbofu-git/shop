import uuid

from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [('support_ai', '0004_conversation_order_context')]

    operations = [
        migrations.CreateModel(
            name='SupportTask',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('kind', models.CharField(default='recommendation', max_length=30)),
                ('title', models.CharField(max_length=80)),
                ('revision', models.PositiveIntegerField(default=1)),
                ('state', models.JSONField(default=dict)),
                ('expires_at', models.DateTimeField()),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('conversation', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE,
                    related_name='tasks', to='support_ai.supportconversation')),
                ('source_turn', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                    related_name='+', to='support_ai.supportturn')),
                ('last_changed_turn', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                    related_name='+', to='support_ai.supportturn')),
            ],
            options={
                'indexes': [models.Index(fields=['conversation', 'updated_at', 'id'], name='support_task_directory')],
                'constraints': [
                    models.CheckConstraint(condition=models.Q(revision__gte=1), name='support_task_revision_positive'),
                    models.CheckConstraint(condition=models.Q(kind='recommendation'), name='support_task_recommendation'),
                ],
            },
        ),
        migrations.AddField(
            model_name='supportconversation', name='active_task',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                related_name='+', to='support_ai.supporttask'),
        ),
    ]
