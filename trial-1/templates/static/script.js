const input = document.getElementById("user-input");
const sendButton = document.getElementById("send-button");
const chatBox = document.getElementById("chat-box");
const newChatButton = document.getElementById("new-chat-button");
const chatHistory = document.getElementById("chat-history");

// =====================================================
// CURRENT USER
// =====================================================

const userElement =
    document.getElementById("studybot-user");

const currentUsername =
    userElement?.dataset.username || "guest";
const profileStorageId =
    userElement?.dataset.profileId || currentUsername;


// =====================================================
// USER-SPECIFIC STORAGE KEYS
// =====================================================

const chatsStorageKey =
    "studybotChats_profile_" + profileStorageId;

const currentChatStorageKey =
    "studybotCurrentChatId_profile_" + profileStorageId;


// =====================================================
// CHAT DATA
// =====================================================

let chats = JSON.parse(
    localStorage.getItem(chatsStorageKey)
) || [];

let currentChatId =
    localStorage.getItem(currentChatStorageKey) || null;


// =====================================================
// LOAD PROFILE CHATS FROM SERVER
// =====================================================

async function loadServerChats() {

    try {

        const response = await fetch(
            "/api/chats"
        );

        if (!response.ok) {
            return false;
        }

        const data = await response.json();

        if (Array.isArray(data.chats)) {

            chats = data.chats;

            const savedCurrent =
                localStorage.getItem(currentChatStorageKey);

            if (
                savedCurrent &&
                chats.some(chat => chat.id === savedCurrent)
            ) {

                currentChatId = savedCurrent;

            } else {

                currentChatId = chats[0]?.id || null;

            }

            saveChats();
            saveCurrentChatId();

        }

        return true;

    } catch (error) {

        console.warn(
            "Could not load server chat history:",
            error
        );

        return false;

    }

}


// =====================================================
// SAVE CHATS
// =====================================================

function saveChats() {

    localStorage.setItem(
        chatsStorageKey,
        JSON.stringify(chats)
    );

}


// =====================================================
// SAVE CURRENT CHAT
// =====================================================

function saveCurrentChatId() {

    if (currentChatId) {

        localStorage.setItem(
            currentChatStorageKey,
            currentChatId
        );

    } else {

        localStorage.removeItem(
            currentChatStorageKey
        );

    }

}


// =====================================================
// CREATE NEW CHAT
// =====================================================

function createNewChat() {

    const newChat = {

        id: Date.now().toString(),

        title: "New Chat",

        messages: []

    };

    chats.unshift(newChat);

    currentChatId = newChat.id;

    saveChats();
    saveCurrentChatId();

    renderChatHistory();

    showWelcomeMessage();

    input.value = "";

    input.focus();

}


// =====================================================
// SHOW WELCOME MESSAGE
// =====================================================

function showWelcomeMessage() {

    chatBox.innerHTML = `

        <div class="message bot-message">

            <div class="message-name">
                🤖 StudyBot
            </div>

            <div class="bot-response">

                <p>
                    What would you like to study today?
                </p>

            </div>

        </div>

    `;

}


// =====================================================
// GET CURRENT CHAT
// =====================================================

function getCurrentChat() {

    return chats.find(
        chat => chat.id === currentChatId
    );

}


// =====================================================
// SEND MESSAGE
// =====================================================

function sendMessage() {

    const message = input.value.trim();

    if (message === "") {
        return;
    }


    // =================================================
    // CREATE CHAT IF NEEDED
    // =================================================

    if (!currentChatId) {

        createNewChat();

    }


    const currentChat = getCurrentChat();

    if (!currentChat) {
        return;
    }


    // =================================================
    // CREATE CHAT TITLE
    // =================================================

    if (currentChat.messages.length === 0) {

        currentChat.title =
            message.substring(0, 35);

        if (message.length > 35) {

            currentChat.title += "...";

        }

    }


    // =================================================
    // CREATE USER MESSAGE
    // =================================================

    const userMessageData = {

        role: "user",

        text: message,

        emotion: null,

        timestamp:
            new Date().toISOString(),

        jobId: null

    };


    currentChat.messages.push(
        userMessageData
    );


    saveChats();

    saveCurrentChatId();

    renderChatHistory();


    // =================================================
    // DISPLAY USER MESSAGE
    // =================================================

    const userMessage =
        document.createElement("div");

    userMessage.classList.add(
        "message",
        "user-message"
    );


    const userName =
        document.createElement("div");

    userName.classList.add(
        "message-name"
    );

    userName.textContent =
        "👤 You";


    const userText =
        document.createElement("p");

    userText.textContent =
        message;


    userMessage.appendChild(
        userName
    );

    userMessage.appendChild(
        userText
    );

    chatBox.appendChild(
        userMessage
    );


    // =================================================
    // CLEAR INPUT
    // =================================================

    input.value = "";


    // =================================================
    // SCROLL
    // =================================================

    chatBox.scrollTop =
        chatBox.scrollHeight;


    // =================================================
    // THINKING MESSAGE
    // =================================================

    const thinkingMessage =
        createThinkingMessage();

    chatBox.appendChild(
        thinkingMessage
    );


    chatBox.scrollTop =
        chatBox.scrollHeight;


    // =================================================
    // CONVERSATION HISTORY
    // =================================================

    const conversationHistory =
        currentChat.messages
            .slice(0, -1)
            .slice(-12)
            .map(message => ({

                role: message.role,

                text: message.text

            }));


    // =================================================
    // SEND TO FLASK
    // =================================================

    fetch("/chat", {

        method: "POST",

        headers: {

            "Content-Type":
                "application/json"

        },

        body: JSON.stringify({

            message: message,

            history:
                conversationHistory,

            chat_id:
                currentChat.id

        })

    })

    .then(response => {

        if (!response.ok) {

            throw new Error(
                "Server error"
            );

        }

        return response.json();

    })

    .then(data => {

        // =================================================
        // SAVE BACKGROUND JOB ID
        // =================================================

        userMessageData.jobId =
            data.job_id;

        saveChats();


        // =================================================
        // START POLLING
        // =================================================

        pollAIJob(

            data.job_id,

            currentChat.id,

            userMessageData,

            thinkingMessage

        );

    })

    .catch(error => {

        console.error(
            "Error starting AI job:",
            error
        );


        if (
            thinkingMessage &&
            thinkingMessage.isConnected
        ) {

            thinkingMessage.remove();

        }


        showErrorMessage();

    });

}


// =====================================================
// CREATE THINKING MESSAGE
// =====================================================

function createThinkingMessage() {

    const thinkingMessage =
        document.createElement("div");


    thinkingMessage.classList.add(
    "message",
    "bot-message",
    "thinking-message"
);


    thinkingMessage.innerHTML = `

        <div class="message-name">
            🤖 StudyBot
        </div>

        <div class="bot-response">

            <p>
                Thinking... 🤔
            </p>

        </div>

    `;


    return thinkingMessage;

}


// =====================================================
// POLL AI JOB
// =====================================================

function pollAIJob(
    jobId,
    chatId,
    userMessageData,
    thinkingMessage
) {

    fetch(
        `/chat-status/${jobId}`
    )

    .then(response => {

        if (!response.ok) {

            throw new Error(
                "Job status unavailable"
            );

        }

        return response.json();

    })

    .then(data => {

        // =================================================
        // STILL PROCESSING
        // =================================================

        if (
            data.status === "processing"
        ) {

            setTimeout(

                function () {

                    pollAIJob(

                        jobId,

                        chatId,

                        userMessageData,

                        thinkingMessage

                    );

                },

                1000

            );

            return;

        }


        // =================================================
        // JOB COMPLETED
        // =================================================

        if (
            data.status === "completed"
        ) {

            completeAIJob(

                chatId,

                userMessageData,

                thinkingMessage,

                data

            );

            return;

        }


        // =================================================
        // JOB FAILED
        // =================================================

        if (
            data.status === "failed"
        ) {

            console.error(
                "AI job failed."
            );


           if (thinkingMessage) {
    thinkingMessage.remove();
}


            userMessageData.jobId =
                null;

            saveChats();

            showErrorMessage();

            return;

        }


        // =================================================
        // JOB NOT FOUND
        // =================================================

        if (
            data.status === "not_found"
        ) {

            console.error(
                "AI job was not found."
            );


            if (
                thinkingMessage &&
                thinkingMessage.isConnected
            ) {

                thinkingMessage.remove();

            }


            userMessageData.jobId =
                null;

            saveChats();

            showErrorMessage();

            return;

        }

    })

    .catch(error => {

        console.error(
            "Error checking AI job:",
            error
        );


        setTimeout(

            function () {

                pollAIJob(

                    jobId,

                    chatId,

                    userMessageData,

                    thinkingMessage

                );

            },

            2000

        );

    });

}


// =====================================================
// COMPLETE AI JOB
// =====================================================

function completeAIJob(
    chatId,
    userMessageData,
    thinkingMessage,
    data
) {

    const chat =
        chats.find(
            chat => chat.id === chatId
        );


    if (!chat) {

        console.error(
            "Chat not found:",
            chatId
        );

        return;

    }


    // =================================================
    // SAVE EMOTION
    // =================================================

    userMessageData.emotion =
        data.emotion || "neutral";


    // =================================================
    // GET COMPLETED JOB ID
    // =================================================

    const completedJobId =
        data.job_id ||
        userMessageData.jobId ||
        null;


    // =================================================
    // REMOVE JOB ID FROM USER MESSAGE
    // =================================================

    userMessageData.jobId =
        null;


    // =================================================
    // CHECK IF BOT RESPONSE ALREADY EXISTS
    // =================================================

    const alreadySaved =
        chat.messages.some(

            message => {

                return (
                    message.role === "bot" &&
                    message.jobId === completedJobId
                );

            }

        );


    // =================================================
    // SAVE BOT RESPONSE
    // =================================================

    if (alreadySaved) {

        console.log(
            "BOT RESPONSE ALREADY SAVED - SKIPPING DISPLAY"
        );

        if (
            thinkingMessage &&
            thinkingMessage.isConnected
        ) {
            thinkingMessage.remove();
        }

        return;

    }


    chat.messages.push({

        role: "bot",

        text: data.reply,

        jobId: completedJobId,

        timestamp:
            new Date().toISOString()

    });


    console.log(
        "BOT RESPONSE SAVED:",
        data.reply
    );


    // =================================================
    // SAVE TO LOCAL STORAGE
    // =================================================

    saveChats();

    saveCurrentChatId();


    // =================================================
    // REMOVE THINKING MESSAGE
    // =================================================

    if (
        thinkingMessage &&
        thinkingMessage.isConnected
    ) {

        thinkingMessage.remove();

    }


    // =================================================
    // DISPLAY BOT RESPONSE
    // =================================================

    if (
        currentChatId === chatId
    ) {

        const botMessage =
            document.createElement("div");


        botMessage.classList.add(
            "message",
            "bot-message"
        );


        botMessage.innerHTML = `

            <div class="message-name">

                🤖 StudyBot

            </div>

            <div class="bot-response">

                ${marked.parse(data.reply)}

            </div>

        `;


        chatBox.appendChild(
            botMessage
        );


        chatBox.scrollTop =
            chatBox.scrollHeight;

    }


    // =================================================
    // UPDATE SIDEBAR
    // =================================================

    renderChatHistory();

}


// =====================================================
// SHOW ERROR MESSAGE
// =====================================================

function showErrorMessage() {

    const errorMessage =
        document.createElement("div");


    errorMessage.classList.add(
        "message",
        "bot-message"
    );


    errorMessage.innerHTML = `

        <div class="message-name">

            🤖 StudyBot

        </div>

        <div class="bot-response">

            <p>

                Sorry, I couldn't connect
                to the AI service right now.

                Please try again in a moment. 😕

            </p>

        </div>

    `;


    chatBox.appendChild(
        errorMessage
    );


    chatBox.scrollTop =
        chatBox.scrollHeight;

}


// =====================================================
// RESUME PENDING AI JOBS
// =====================================================

function resumePendingJobs(chat) {

    if (!chat) {
        return;
    }


    chat.messages.forEach(
        message => {

            if (
                message.role === "user" &&
                message.jobId
            ) {

                // A completed job has a bot message with the same job ID
                // already stored in the chat. Do NOT poll it again, or its
                // old reply will be appended to the bottom of the chat.
                const hasCompletedResponse =
                    chat.messages.some(
                        savedMessage =>
                            savedMessage.role === "bot" &&
                            savedMessage.jobId === message.jobId
                    );

                if (hasCompletedResponse) {
                    return;
                }

                console.log(
                    "Resuming pending AI job:",
                    message.jobId
                );


            const existingThinking =
    chatBox.querySelector(".thinking-message");

if (!existingThinking) {

    const thinkingMessage =
        createThinkingMessage();

    thinkingMessage.classList.add(
        "thinking-message"
    );

    chatBox.appendChild(
        thinkingMessage
    );

    pollAIJob(
        message.jobId,
        chat.id,
        message,
        thinkingMessage
    );
}

            }

        }
    );

}


// =====================================================
// LOAD CHAT
// =====================================================

function loadChat(chatId) {

    const chat =
        chats.find(
            chat => chat.id === chatId
        );


    if (!chat) {
        return;
    }


    currentChatId =
        chatId;

    saveCurrentChatId();


    chatBox.innerHTML =
        "";


    // =================================================
    // DISPLAY SAVED MESSAGES
    // =================================================

    chat.messages.forEach(
        message => {

            const messageDiv =
                document.createElement(
                    "div"
                );


            // =================================================
            // USER MESSAGE
            // =================================================

            if (
                message.role === "user"
            ) {

                messageDiv.classList.add(
                    "message",
                    "user-message"
                );


                const name =
                    document.createElement(
                        "div"
                    );


                name.classList.add(
                    "message-name"
                );


                name.textContent =
                    "👤 You";


                const text =
                    document.createElement(
                        "p"
                    );


                text.textContent =
                    message.text;


                messageDiv.appendChild(
                    name
                );

                messageDiv.appendChild(
                    text
                );

            }


            // =================================================
            // BOT MESSAGE
            // =================================================

            else if (
                message.role === "bot"
            ) {

                messageDiv.classList.add(
                    "message",
                    "bot-message"
                );


                messageDiv.innerHTML = `

                    <div class="message-name">

                        🤖 StudyBot

                    </div>

                    <div class="bot-response">

                        ${marked.parse(
                            message.text
                        )}

                    </div>

                `;

            }


            chatBox.appendChild(
                messageDiv
            );

        }
    );


    chatBox.scrollTop =
        chatBox.scrollHeight;


    input.focus();


    renderChatHistory();


    // =================================================
    // RESUME PENDING JOBS
    // =================================================

    resumePendingJobs(chat);

}


// =====================================================
// DISPLAY CHAT HISTORY
// =====================================================

function renderChatHistory() {

    chatHistory.innerHTML =
        "";


    chats.forEach(
        chat => {

            if (
                !chat.messages ||
                chat.messages.length === 0
            ) {
                return;
            }


            const chatItem =
                document.createElement(
                    "div"
                );


            chatItem.classList.add(
                "chat-history-item"
            );


            if (
                chat.id === currentChatId
            ) {

                chatItem.classList.add(
                    "active-chat"
                );

            }


            // =================================================
            // CHAT TITLE
            // =================================================

            const title =
                document.createElement(
                    "span"
                );


            title.classList.add(
                "chat-title"
            );


            title.textContent =
                "💬 " + chat.title;


            // =================================================
            // DELETE BUTTON
            // =================================================

            const deleteButton =
                document.createElement(
                    "button"
                );


            deleteButton.textContent =
                "×";


            deleteButton.classList.add(
                "delete-chat"
            );


            // =================================================
            // OPEN CHAT
            // =================================================

            chatItem.addEventListener(
                "click",
                function () {

                    loadChat(
                        chat.id
                    );

                }
            );


            // =================================================
            // DELETE CHAT
            // =================================================

            deleteButton.addEventListener(
                "click",
                function (event) {

                    event.stopPropagation();

                    deleteChat(
                        chat.id
                    );

                }
            );


            // =================================================
            // ADD ELEMENTS
            // =================================================

            chatItem.appendChild(
                title
            );

            chatItem.appendChild(
                deleteButton
            );


            chatHistory.appendChild(
                chatItem
            );

        }
    );

}


// =====================================================
// DELETE CHAT
// =====================================================

async function deleteChat(chatId) {

    chats =
        chats.filter(
            chat => chat.id !== chatId
        );


    saveChats();


    try {

        await fetch(
            `/api/chats/${encodeURIComponent(chatId)}`,
            {
                method: "DELETE"
            }
        );

    } catch (error) {

        console.warn(
            "Could not delete server chat:",
            error
        );

    }


    if (
        currentChatId === chatId
    ) {

        currentChatId =
            null;

        saveCurrentChatId();

        showWelcomeMessage();

    }


    renderChatHistory();

}


// =====================================================
// NEW CHAT BUTTON
// =====================================================

if (newChatButton) {

    newChatButton.addEventListener(
        "click",
        function () {

            createNewChat();

        }
    );

}


// =====================================================
// ENTER KEY
// =====================================================
//
// ENTER = SEND MESSAGE
// SHIFT + ENTER = DO NOTHING SPECIAL
//
// Since the input is currently <input type="text">,
// pressing Enter will send the message.
//

if (input) {

    input.addEventListener(
        "keydown",
        function (event) {

            if (event.key === "Enter") {

                event.preventDefault();

                sendMessage();

            }

        }
    );

}


// =====================================================
// SEND BUTTON
// =====================================================

if (sendButton) {

    sendButton.addEventListener(
        "click",
        function () {

            sendMessage();

        }
    );

}


// =====================================================
// INITIALIZE APP
// =====================================================

async function initializeApp() {

    await loadServerChats();

    renderChatHistory();


    // =================================================
    // RESTORE PREVIOUS CHAT
    // =================================================

    if (currentChatId) {

        const savedChat =
            chats.find(
                chat => chat.id === currentChatId
            );


        if (
            savedChat &&
            savedChat.messages &&
            savedChat.messages.length > 0
        ) {

            loadChat(
                savedChat.id
            );

            return;

        }

    }


    // =================================================
    // FALLBACK TO NEWEST CHAT
    // =================================================

    if (chats.length > 0) {

        const chatsWithMessages =
            chats.filter(
                chat =>
                    chat.messages &&
                    chat.messages.length > 0
            );


        if (
            chatsWithMessages.length > 0
        ) {

            loadChat(
                chatsWithMessages[0].id
            );

        } else {

            showWelcomeMessage();

        }

    } else {

        showWelcomeMessage();

    }

}


initializeApp();
