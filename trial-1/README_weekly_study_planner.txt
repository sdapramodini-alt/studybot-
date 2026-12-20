StudyBot Weekly Study Planner — changed files only

Files in this package:
- app.py
- templates/quiz_schedule.html

How to apply safely:
1. Stop the StudyBot Flask server in VS Code (Ctrl+C in the terminal).
2. Make a backup copy of your current app.py and templates/quiz_schedule.html.
3. Replace the project's app.py with this package's app.py.
4. Replace the project's templates/quiz_schedule.html with this package's templates/quiz_schedule.html.
5. In the VS Code terminal, activate the same virtual environment you use to run StudyBot.
6. To support Excel .xlsx uploads, run: python -m pip install openpyxl
7. Restart StudyBot using the same command you normally use.

The app.py update creates the new review-draft table automatically in the existing SQLite database. No manual database migration is needed.

The Weekly Study Planner first extracts fixed classes/commitments, lets you review/edit them, and only then generates the plan. Completion status and rescheduling are saved for the selected profile. Existing manual quiz scheduling, quiz history, reminders, and the left sidebar are retained.
